import {
  Injectable,
  BadRequestException,
  NotFoundException,
  Logger,
  Optional,
} from '@nestjs/common';
import { PrismaService } from '../prisma/prisma.service';
import { StorageService } from '../storage/storage.service';
import { GoogleDriveService } from '../storage/google-drive.service';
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
    @Optional() private readonly googleDriveService?: GoogleDriveService,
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
        userId,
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

  async registerGdriveMedia(
    userId: string,
    dto: {
      fileId: string;
      fileName?: string;
      mimeType?: string;
      fileSize?: number;
      duration?: number;
      width?: number;
      height?: number;
      contentId?: string;
    },
  ) {
    const fileId = String(dto?.fileId || '').trim();
    if (!fileId) {
      throw new BadRequestException('Google Drive fileId is required.');
    }

    let meta = {
      id: fileId,
      name: dto.fileName || 'video.mp4',
      mimeType: dto.mimeType || 'video/mp4',
      size: Number(dto.fileSize || 0),
    };

    if (this.googleDriveService) {
      const driveMeta = await this.googleDriveService.getFileMetadata(fileId, userId);
      meta = {
        id: driveMeta.id,
        name: dto.fileName || driveMeta.name,
        mimeType: dto.mimeType || driveMeta.mimeType,
        size: Number(dto.fileSize || driveMeta.size || 0),
      };
    }

    const storageKey = GoogleDriveService.buildStorageKey(userId, meta.id);
    const existing = await this.prisma.media.findFirst({
      where: {
        storageKey,
        OR: [{ userId }, { content: { userId } }],
      },
      orderBy: { createdAt: 'desc' },
    });

    if (existing) {
      return {
        ...existing,
        url: this.storageService.getPublicUrl(existing.storageKey),
      };
    }

    const isVideo = meta.mimeType.startsWith('video/');
    const media = await this.prisma.media.create({
      data: {
        userId,
        contentId: dto.contentId || null,
        storageKey,
        originalName: meta.name,
        mimeType: meta.mimeType,
        fileSize: meta.size,
        duration: dto.duration ?? (isVideo ? Math.max(5, Math.round(meta.size / (1024 * 500))) : null),
        width: dto.width ?? (isVideo ? 1080 : 1200),
        height: dto.height ?? (isVideo ? 1920 : 630),
      },
    });

    return {
      ...media,
      url: this.storageService.getPublicUrl(media.storageKey),
    };
  }

  async getMediaList(userId: string, page: number = 1, limit: number = 20) {
    const pageVal = Number(page);
    const limitVal = Number(limit);
    const pageNum = (!isNaN(pageVal) && pageVal > 0) ? pageVal : 1;
    const limitNum = (!isNaN(limitVal) && limitVal > 0) ? limitVal : 20;
    const skip = (pageNum - 1) * limitNum;

    const ownerFilter = {
      OR: [
        { userId },
        { storageKey: { startsWith: `media/${userId}/` } },
        { storageKey: { startsWith: `gdrive:${userId}:` } },
        { content: { userId } },
      ],
    };

    // List media belonging to content created by user or unassigned uploaded by user
    const [items, total] = await Promise.all([
      this.prisma.media.findMany({
        where: ownerFilter,
        orderBy: { createdAt: 'desc' },
        skip,
        take: limitNum,
      }),
      this.prisma.media.count({
        where: ownerFilter,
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
          { userId },
          { storageKey: { startsWith: `media/${userId}/` } },
          { storageKey: { startsWith: `gdrive:${userId}:` } },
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

    const entries = fs.readdirSync(outputDir, { withFileTypes: true });
    const discovered: Array<{
      fileName: string;
      fullPath: string;
      captionFile: string;
      thumbFile: string;
    }> = [];

    for (const entry of entries) {
      if (entry.isFile() && entry.name.endsWith('.mp4') && !entry.name.startsWith('_')) {
        const baseName = entry.name.slice(0, -4);
        discovered.push({
          fileName: entry.name,
          fullPath: path.join(outputDir, entry.name),
          captionFile: path.join(outputDir, `${baseName}_caption.txt`),
          thumbFile: path.join(outputDir, `${baseName}_thumbnail.jpg`),
        });
      } else if (entry.isDirectory()) {
        const subVideo = path.join(outputDir, entry.name, 'video.mp4');
        if (fs.existsSync(subVideo)) {
          discovered.push({
            fileName: `${entry.name}/video.mp4`,
            fullPath: subVideo,
            captionFile: path.join(outputDir, entry.name, 'caption.txt'),
            thumbFile: path.join(outputDir, entry.name, 'thumbnail.jpg'),
          });
        }
      }
    }

    const videoFileNames = discovered.map((d) => d.fileName);

    // Check publication in DB
    const mediaRecords = videoFileNames.length
      ? await this.prisma.media.findMany({
          where: {
            originalName: { in: videoFileNames },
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
        })
      : [];

    const dbMediaMap = new Map<string, any>();
    for (const m of mediaRecords) {
      dbMediaMap.set(m.originalName, m);
    }

    const result = discovered.map((item) => {
      const f = item.fileName;
      const stat = fs.statSync(item.fullPath);

      let caption = '';
      if (fs.existsSync(item.captionFile)) {
        try {
          caption = fs.readFileSync(item.captionFile, 'utf8').trim();
        } catch {
          // ignore
        }
      }

      const hasThumbnail = fs.existsSync(item.thumbFile);
      const relThumb = f.includes('/')
        ? `${f.split('/')[0]}/thumbnail.jpg`
        : `${f.slice(0, -4)}_thumbnail.jpg`;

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
        thumbnailUrl: hasThumbnail ? `/output-final/${relThumb}` : null,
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
    const parts = safeName.split('/');
    const badNames = new Set(['__proto__', 'constructor', 'prototype', '.', '..']);
    if (
      !safeName ||
      safeName !== fileName ||
      safeName.length > 240 ||
      safeName.includes('\0') ||
      safeName.includes('\\') ||
      safeName.includes('..') ||
      parts.length > 2 ||
      parts.some((p) => !p || badNames.has(p.toLowerCase())) ||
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
    const captionFile = safeName.includes('/')
      ? path.resolve(outputDir, safeName.split('/')[0], 'caption.txt')
      : path.resolve(outputDir, `${baseName}_caption.txt`);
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
    const sanitizedBase = safeName.slice(0, -4).replace(/[^a-zA-Z0-9_-]/g, '_');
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

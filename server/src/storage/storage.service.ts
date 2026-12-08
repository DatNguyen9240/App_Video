import { Injectable, Logger, OnModuleInit, Optional } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import {
  S3Client,
  PutObjectCommand,
  DeleteObjectCommand,
  GetObjectCommand,
  HeadBucketCommand,
  CreateBucketCommand,
} from '@aws-sdk/client-s3';
import { getSignedUrl } from '@aws-sdk/s3-request-presigner';
import * as crypto from 'crypto';
import * as fs from 'fs';
import * as path from 'path';
import { GoogleDriveService } from './google-drive.service';

export interface UploadResult {
  storageKey: string;
  publicUrl: string;
  fileSize: number;
  mimeType: string;
}

@Injectable()
export class StorageService implements OnModuleInit {
  private readonly logger = new Logger(StorageService.name);
  private s3Client: S3Client;
  private bucket: string;
  private publicBaseUrl: string;
  private isS3Available = false;
  private readonly localStorageDir: string;
  private inferredOrigin = '';

  constructor(
    private readonly configService: ConfigService,
    @Optional() private readonly googleDriveService?: GoogleDriveService,
  ) {
    this.bucket = this.configService.get<string>('S3_BUCKET_NAME', 'social-media-assets');
    const endpoint = this.configService.get<string>('S3_ENDPOINT', 'http://localhost:9000');
    const region = this.configService.get<string>('S3_REGION', 'us-east-1');
    const accessKeyId = this.configService.get<string>('S3_ACCESS_KEY', 'minioadmin');
    const secretAccessKey = this.configService.get<string>('S3_SECRET_KEY', 'minioadmin_secret');
    const forcePathStyle = this.configService.get<string>('S3_FORCE_PATH_STYLE', 'true') === 'true';

    this.publicBaseUrl = this.configService.get<string>(
      'S3_PUBLIC_BASE_URL',
      `${endpoint}/${this.bucket}`,
    );

    this.s3Client = new S3Client({
      endpoint,
      region,
      credentials: {
        accessKeyId,
        secretAccessKey,
      },
      forcePathStyle,
    });

    this.localStorageDir = path.resolve(process.cwd(), 'uploads');
    if (!fs.existsSync(this.localStorageDir)) {
      fs.mkdirSync(this.localStorageDir, { recursive: true });
    }
  }

  async onModuleInit() {
    try {
      await this.s3Client.send(new HeadBucketCommand({ Bucket: this.bucket }));
      this.isS3Available = true;
      this.logger.log(`S3/MinIO bucket '${this.bucket}' is available.`);
    } catch (err) {
      try {
        await this.s3Client.send(new CreateBucketCommand({ Bucket: this.bucket }));
        this.isS3Available = true;
        this.logger.log(`Created S3/MinIO bucket '${this.bucket}'.`);
      } catch (createErr) {
        this.isS3Available = false;
        this.logger.warn(`S3/MinIO not reachable (${createErr.message}). Using local filesystem storage at ${this.localStorageDir}`);
      }
    }
  }

  /**
   * Uploads file buffer to S3 / MinIO or local fallback.
   */
  async uploadFile(buffer: Buffer, storageKey: string, mimeType: string): Promise<UploadResult> {
    const fileSize = buffer.length;

    if (this.isS3Available) {
      try {
        await this.s3Client.send(
          new PutObjectCommand({
            Bucket: this.bucket,
            Key: storageKey,
            Body: buffer,
            ContentType: mimeType,
          }),
        );
        const publicUrl = `${this.publicBaseUrl}/${storageKey}`;
        return { storageKey, publicUrl, fileSize, mimeType };
      } catch (err) {
        this.logger.error(`S3 upload failed for ${storageKey}: ${err.message}. Falling back to local storage.`);
      }
    }

    // Local filesystem storage fallback
    const localFilePath = path.join(this.localStorageDir, storageKey);
    const localDirPath = path.dirname(localFilePath);
    if (!fs.existsSync(localDirPath)) {
      fs.mkdirSync(localDirPath, { recursive: true });
    }
    fs.writeFileSync(localFilePath, buffer);
    const origin = this.getPublicOrigin();
    const publicUrl = origin ? `${origin}/uploads/${storageKey}` : `/uploads/${storageKey}`;
    return { storageKey, publicUrl, fileSize, mimeType };
  }

  /**
   * Deletes a file from storage.
   */
  async deleteFile(storageKey: string): Promise<void> {
    if (GoogleDriveService.isGdriveStorageKey(storageKey)) {
      if (this.googleDriveService) {
        const parsed = GoogleDriveService.parseStorageKey(storageKey);
        await this.googleDriveService.deleteFile(parsed.fileId, parsed.userId);
      }
      return;
    }

    if (this.isS3Available) {
      try {
        await this.s3Client.send(
          new DeleteObjectCommand({
            Bucket: this.bucket,
            Key: storageKey,
          }),
        );
      } catch (err) {
        this.logger.warn(`Failed to delete ${storageKey} from S3: ${err.message}`);
      }
    }

    const localFilePath = path.join(this.localStorageDir, storageKey);
    if (fs.existsSync(localFilePath)) {
      try {
        fs.unlinkSync(localFilePath);
      } catch (err) {
        this.logger.warn(`Failed to delete local file ${localFilePath}: ${err.message}`);
      }
    }
  }

  /**
   * Generates a pre-signed download URL for private files.
   */
  async getPresignedDownloadUrl(storageKey: string, expiresInSeconds: number = 3600): Promise<string> {
    if (this.isS3Available) {
      try {
        const command = new GetObjectCommand({
          Bucket: this.bucket,
          Key: storageKey,
        });
        return await getSignedUrl(this.s3Client, command, { expiresIn: expiresInSeconds });
      } catch (err) {
        this.logger.error(`Failed to generate presigned URL for ${storageKey}: ${err.message}`);
      }
    }
    return `${this.publicBaseUrl}/${storageKey}`;
  }

  /**
   * Gets absolute local path of a file if available, or downloads buffer.
   */
  async getFileBuffer(storageKey: string): Promise<Buffer> {
    if (GoogleDriveService.isGdriveStorageKey(storageKey)) {
      if (!this.googleDriveService) {
        throw new Error('GoogleDriveService is not initialized.');
      }
      const parsed = GoogleDriveService.parseStorageKey(storageKey);
      return this.googleDriveService.downloadFileBuffer(parsed.fileId, parsed.userId);
    }

    const localFilePath = path.join(this.localStorageDir, storageKey);
    if (fs.existsSync(localFilePath)) {
      return fs.readFileSync(localFilePath);
    }

    if (this.isS3Available) {
      const response = await this.s3Client.send(
        new GetObjectCommand({
          Bucket: this.bucket,
          Key: storageKey,
        }),
      );
      const streamToBuffer = (stream: any): Promise<Buffer> =>
        new Promise((resolve, reject) => {
          const chunks: any[] = [];
          stream.on('data', (chunk: any) => chunks.push(chunk));
          stream.on('error', reject);
          stream.on('end', () => resolve(Buffer.concat(chunks)));
        });
      return streamToBuffer(response.Body);
    }

    throw new Error(`File '${storageKey}' not found in storage.`);
  }

  private inferMimeType(storageKey: string): string {
    const ext = path.extname(storageKey || '').toLowerCase();
    const map: Record<string, string> = {
      '.jpg': 'image/jpeg',
      '.jpeg': 'image/jpeg',
      '.png': 'image/png',
      '.webp': 'image/webp',
      '.gif': 'image/gif',
      '.mp4': 'video/mp4',
      '.mov': 'video/quicktime',
      '.webm': 'video/webm',
    };
    return map[ext] || 'application/octet-stream';
  }

  recordOriginFromRequest(req?: {
    protocol?: string;
    headers?: Record<string, any>;
    get?: (name: string) => string | undefined;
  }): void {
    if (!req) return;
    const rawProto = String(req.headers?.['x-forwarded-proto'] || req.protocol || '')
      .split(',')[0]
      .trim()
      .toLowerCase();
    const rawHost = String(req.headers?.['x-forwarded-host'] || req.get?.('host') || req.headers?.['host'] || '')
      .split(',')[0]
      .trim();
    if (rawProto !== 'https' || !rawHost) return;
    const hostOnly = rawHost.split(':')[0].toLowerCase();
    if (!hostOnly || hostOnly === 'localhost' || hostOnly === '127.0.0.1' || hostOnly === '0.0.0.0' || hostOnly === '[::1]') {
      return;
    }
    this.inferredOrigin = `https://${rawHost}`;
  }

  getPublicOrigin(): string {
    const explicit = (this.configService.get<string>('PUBLIC_API_URL', '') || '')
      .trim()
      .replace(/\/+$/, '')
      .replace(/\/api$/i, '');
    if (explicit) return explicit;

    const railwayDomain = (this.configService.get<string>('RAILWAY_PUBLIC_DOMAIN', '') || '')
      .trim()
      .replace(/^https?:\/\//i, '')
      .replace(/\/+$/, '');
    if (railwayDomain) return `https://${railwayDomain}`;

    const railwayStatic = (this.configService.get<string>('RAILWAY_STATIC_URL', '') || '')
      .trim()
      .replace(/\/+$/, '')
      .replace(/\/api$/i, '');
    if (railwayStatic) {
      return /^https?:\/\//i.test(railwayStatic) ? railwayStatic : `https://${railwayStatic}`;
    }

    if (this.inferredOrigin) {
      return this.inferredOrigin;
    }

    const redirectKeys = [
      'THREADS_OAUTH_REDIRECT_URI',
      'META_OAUTH_REDIRECT_URI',
      'GOOGLE_OAUTH_REDIRECT_URI',
      'YOUTUBE_OAUTH_REDIRECT_URI',
      'TIKTOK_OAUTH_REDIRECT_URI',
    ];
    for (const key of redirectKeys) {
      const val = (this.configService.get<string>(key, '') || '').trim();
      if (!val) continue;
      try {
        const parsed = new URL(val);
        if (parsed.protocol === 'https:' && !/^(localhost|127\.0\.0\.1)$/i.test(parsed.hostname)) {
          return parsed.origin;
        }
      } catch {
        // Ignore malformed redirect URI
      }
    }

    return '';
  }

  private getSigningSecret(): string {
    return (
      this.configService.get<string>('JWT_SECRET', '') ||
      'autopub_dev_jwt_secret_change_in_production'
    );
  }

  signPublicMediaToken(storageKey: string, ttlSeconds: number = 86400): string {
    const exp = Math.floor(Date.now() / 1000) + ttlSeconds;
    const payload = Buffer.from(JSON.stringify({ k: storageKey, exp }), 'utf8')
      .toString('base64')
      .replace(/=/g, '')
      .replace(/\+/g, '-')
      .replace(/\//g, '_');
    const sig = crypto
      .createHmac('sha256', this.getSigningSecret())
      .update(payload)
      .digest('base64')
      .replace(/=/g, '')
      .replace(/\+/g, '-')
      .replace(/\//g, '_');
    return `${payload}.${sig}`;
  }

  verifyPublicMediaToken(token: string): { storageKey: string } {
    const parts = String(token || '').split('.');
    if (parts.length !== 2) {
      throw new Error('Invalid media token.');
    }
    const [payload, sig] = parts;
    const expected = crypto
      .createHmac('sha256', this.getSigningSecret())
      .update(payload)
      .digest('base64')
      .replace(/=/g, '')
      .replace(/\+/g, '-')
      .replace(/\//g, '_');
    const sigBuf = Buffer.from(sig);
    const expBuf = Buffer.from(expected);
    if (sigBuf.length !== expBuf.length || !crypto.timingSafeEqual(sigBuf, expBuf)) {
      throw new Error('Invalid media signature.');
    }
    const padded = payload.replace(/-/g, '+').replace(/_/g, '/');
    const decoded = JSON.parse(
      Buffer.from(padded + '='.repeat((4 - (padded.length % 4)) % 4), 'base64').toString('utf8'),
    );
    if (!decoded?.k || (decoded.exp && decoded.exp < Math.floor(Date.now() / 1000))) {
      throw new Error('Media token expired.');
    }
    return { storageKey: decoded.k };
  }

  async getPublicMediaStream(storageKey: string, rangeHeader?: string) {
    if (GoogleDriveService.isGdriveStorageKey(storageKey)) {
      if (!this.googleDriveService) {
        throw new Error('GoogleDriveService is not initialized.');
      }
      const parsed = GoogleDriveService.parseStorageKey(storageKey);
      return this.googleDriveService.getFileStream(parsed.fileId, rangeHeader, parsed.userId);
    }

    const buf = await this.getFileBuffer(storageKey);
    const { Readable } = await import('stream');
    return {
      stream: Readable.from(buf),
      statusCode: 200,
      contentType: this.inferMimeType(storageKey),
      contentLength: String(buf.length),
      contentRange: undefined,
      acceptRanges: 'bytes',
    };
  }

  getPublicUrl(storageKey: string): string {
    if (GoogleDriveService.isGdriveStorageKey(storageKey)) {
      const token = this.signPublicMediaToken(storageKey);
      const origin = this.getPublicOrigin();
      return `${origin}/api/media/public/${token}`;
    }
    if (!this.isS3Available) {
      const origin = this.getPublicOrigin();
      if (origin) {
        return `${origin}/uploads/${storageKey}`;
      }
      const localFilePath = path.join(this.localStorageDir, storageKey);
      if (fs.existsSync(localFilePath)) {
        return `/uploads/${storageKey}`;
      }
    }
    return `${this.publicBaseUrl}/${storageKey}`;
  }
}

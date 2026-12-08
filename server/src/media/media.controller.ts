import {
  Controller,
  Post,
  Get,
  Put,
  Delete,
  Param,
  Query,
  UseInterceptors,
  UploadedFile,
  Body,
  Headers,
  Req,
  Res,
  Optional,
  BadRequestException,
  NotFoundException,
} from '@nestjs/common';
import { FileInterceptor } from '@nestjs/platform-express';
import { ApiTags, ApiOperation, ApiConsumes } from '@nestjs/swagger';
import { Request, Response } from 'express';
import { MediaService } from './media.service';
import { StorageService } from '../storage/storage.service';
import { GoogleDriveService } from '../storage/google-drive.service';
import { DEFAULT_USER_ID } from '../common/constants';

@ApiTags('Media')
@Controller('media')
export class MediaController {
  constructor(
    private readonly mediaService: MediaService,
    private readonly storageService: StorageService,
    @Optional() private readonly googleDriveService?: GoogleDriveService,
  ) {}

  @Post('upload')
  @ApiOperation({ summary: 'Upload an image or video asset to S3/MinIO' })
  @ApiConsumes('multipart/form-data')
  @UseInterceptors(FileInterceptor('file'))
  async upload(
    @UploadedFile() file: Express.Multer.File,
    @Body('contentId') contentId?: string,
    @Headers('x-user-id') userIdHeader?: string,
    @Req() req?: Request,
  ) {
    if (req) {
      this.storageService.recordOriginFromRequest(req);
    }
    const userId = userIdHeader || DEFAULT_USER_ID;
    return this.mediaService.uploadMedia(file, userId, contentId);
  }

  @Get('studio-videos')
  @ApiOperation({ summary: 'List all rendered videos from output/final with metadata and captions' })
  async getStudioVideos() {
    return this.mediaService.getStudioVideos();
  }

  @Post('import-studio-video')
  @ApiOperation({ summary: 'Import a video from output/final into S3/MinIO media library' })
  async importStudioVideo(
    @Body('fileName') fileName: string,
    @Headers('x-user-id') userIdHeader?: string,
  ) {
    const userId = userIdHeader || DEFAULT_USER_ID;
    return this.mediaService.importStudioVideo(userId, fileName);
  }

  @Post('toggle-studio-video-published')
  @ApiOperation({ summary: 'Toggle published status for a studio video' })
  async toggleStudioVideoPublished(
    @Body('fileName') fileName: string,
    @Body('isPublished') isPublished: boolean,
  ) {
    return this.mediaService.toggleStudioVideoPublished(fileName, isPublished);
  }

  @Get('gdrive/status')
  @ApiOperation({ summary: 'Check Google Drive connection status for current workspace user' })
  async getGdriveStatus(@Headers('x-user-id') userIdHeader?: string) {
    const userId = userIdHeader || DEFAULT_USER_ID;
    if (!this.googleDriveService) {
      return { connected: false, email: null, folderId: null };
    }
    return this.googleDriveService.getStatus(userId);
  }

  @Get('gdrive/connect')
  @ApiOperation({ summary: 'Initiate Google Drive OAuth flow' })
  async connectGdrive(
    @Query('redirect') redirectOverride?: string,
    @Headers('x-user-id') userIdHeader?: string,
  ) {
    const userId = userIdHeader || DEFAULT_USER_ID;
    if (!this.googleDriveService) {
      throw new BadRequestException('GoogleDriveService is unavailable.');
    }
    return this.googleDriveService.generateAuthUrl(userId, redirectOverride);
  }

  @Put('gdrive/config')
  @ApiOperation({ summary: 'Update target Google Drive Folder ID or URL for current workspace' })
  async updateGdriveConfig(
    @Body() body: { folderId: string; folderName?: string },
    @Headers('x-user-id') userIdHeader?: string,
  ) {
    const userId = userIdHeader || DEFAULT_USER_ID;
    if (!this.googleDriveService) {
      throw new BadRequestException('GoogleDriveService is unavailable.');
    }
    return this.googleDriveService.setTargetFolder(userId, body?.folderId, body?.folderName);
  }

  @Delete('gdrive/disconnect')
  @ApiOperation({ summary: 'Disconnect Google Drive from workspace' })
  async disconnectGdrive(@Headers('x-user-id') userIdHeader?: string) {
    const userId = userIdHeader || DEFAULT_USER_ID;
    if (!this.googleDriveService) {
      return { success: true, connected: false };
    }
    return this.googleDriveService.disconnect(userId);
  }

  @Get('gdrive/upload-token')
  @ApiOperation({ summary: 'Get short-lived Google Drive access token and target folder for laptop upload' })
  async getGdriveUploadToken(@Headers('x-user-id') userIdHeader?: string) {
    const userId = userIdHeader || DEFAULT_USER_ID;
    if (!this.googleDriveService) {
      throw new BadRequestException('GoogleDriveService is unavailable.');
    }
    return this.googleDriveService.getUploadTarget(userId);
  }

  @Post('register-gdrive')
  @ApiOperation({ summary: 'Register an MP4 already uploaded to Google Drive into Media library' })
  async registerGdrive(
    @Body()
    body: {
      fileId: string;
      fileName?: string;
      mimeType?: string;
      fileSize?: number;
      duration?: number;
      width?: number;
      height?: number;
      contentId?: string;
    },
    @Headers('x-user-id') userIdHeader?: string,
  ) {
    const userId = userIdHeader || DEFAULT_USER_ID;
    return this.mediaService.registerGdriveMedia(userId, body);
  }

  @Get('public/:token')
  @ApiOperation({ summary: 'Signed public media stream endpoint (proxies Google Drive for Threads/TikTok/preview)' })
  async streamPublicMedia(
    @Param('token') token: string,
    @Req() req: Request,
    @Res() res: Response,
  ) {
    let storageKey: string;
    try {
      storageKey = this.storageService.verifyPublicMediaToken(token).storageKey;
    } catch (err: any) {
      throw new BadRequestException(err?.message || 'Invalid media token.');
    }

    try {
      const rangeHeader = req.headers['range'];
      const upstream = await this.storageService.getPublicMediaStream(storageKey, rangeHeader);
      res.status(upstream.statusCode || 200);
      res.setHeader('Content-Type', upstream.contentType || 'video/mp4');
      res.setHeader('Accept-Ranges', upstream.acceptRanges || 'bytes');
      if (upstream.contentLength) {
        res.setHeader('Content-Length', upstream.contentLength);
      }
      if (upstream.contentRange) {
        res.setHeader('Content-Range', upstream.contentRange);
      }

      if (req.method === 'HEAD') {
        upstream.stream?.destroy?.();
        res.end();
        return;
      }

      upstream.stream.on('error', () => {
        if (!res.headersSent) {
          res.status(502).end();
        } else {
          res.end();
        }
      });
      res.on('close', () => {
        if (!res.writableEnded) {
          upstream.stream?.destroy?.();
        }
      });
      upstream.stream.pipe(res);
    } catch (err: any) {
      throw new NotFoundException(err?.message || 'Media stream unavailable.');
    }
  }

  @Get()
  @ApiOperation({ summary: 'List uploaded media assets' })
  async getList(
    @Query('page') page?: number,
    @Query('limit') limit?: number,
    @Headers('x-user-id') userIdHeader?: string,
  ) {
    const userId = userIdHeader || DEFAULT_USER_ID;
    return this.mediaService.getMediaList(userId, page, limit);
  }

  @Delete(':id')
  @ApiOperation({ summary: 'Delete a media asset' })
  async delete(
    @Param('id') id: string,
    @Headers('x-user-id') userIdHeader?: string,
  ) {
    const userId = userIdHeader || DEFAULT_USER_ID;
    return this.mediaService.deleteMedia(id, userId);
  }
}

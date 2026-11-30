import {
  Controller,
  Post,
  Get,
  Delete,
  Param,
  Query,
  UseInterceptors,
  UploadedFile,
  Body,
  Headers,
} from '@nestjs/common';
import { FileInterceptor } from '@nestjs/platform-express';
import { ApiTags, ApiOperation, ApiConsumes } from '@nestjs/swagger';
import { MediaService } from './media.service';
import { DEFAULT_USER_ID } from '../common/constants';

@ApiTags('Media')
@Controller('media')
export class MediaController {
  constructor(private readonly mediaService: MediaService) {}

  @Post('upload')
  @ApiOperation({ summary: 'Upload an image or video asset to S3/MinIO' })
  @ApiConsumes('multipart/form-data')
  @UseInterceptors(FileInterceptor('file'))
  async upload(
    @UploadedFile() file: Express.Multer.File,
    @Body('contentId') contentId?: string,
    @Headers('x-user-id') userIdHeader?: string,
  ) {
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

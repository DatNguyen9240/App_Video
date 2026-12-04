import { Global, Module } from '@nestjs/common';
import { StorageService } from './storage.service';
import { GoogleDriveService } from './google-drive.service';
import { EncryptionService } from '../common/services/encryption.service';

@Global()
@Module({
  providers: [EncryptionService, GoogleDriveService, StorageService],
  exports: [GoogleDriveService, StorageService],
})
export class StorageModule {}

import { GoogleDriveService } from './google-drive.service';
import { StorageService } from './storage.service';
import { ConfigService } from '@nestjs/config';

describe('GoogleDriveService & StorageService Drive integration', () => {
  it('parses and builds gdrive storage keys cleanly', () => {
    expect(GoogleDriveService.isGdriveStorageKey('gdrive:user-1:file-abc')).toBe(true);
    expect(GoogleDriveService.isGdriveStorageKey('media/user-1/a.mp4')).toBe(false);

    expect(GoogleDriveService.buildStorageKey('user-1', 'file-abc')).toBe('gdrive:user-1:file-abc');
    expect(GoogleDriveService.parseStorageKey('gdrive:user-1:file-abc')).toEqual({
      userId: 'user-1',
      fileId: 'file-abc',
    });
    expect(GoogleDriveService.parseStorageKey('gdrive:file-only')).toEqual({
      fileId: 'file-only',
    });
  });

  it('extracts folderId from Drive URLs and rejects numeric account IDs', () => {
    expect(
      GoogleDriveService.extractFolderId(
        'https://drive.google.com/drive/folders/1F5m2t3uPxSlicE8PQW70xjf7FSC6345g?usp=sharing',
      ),
    ).toBe('1F5m2t3uPxSlicE8PQW70xjf7FSC6345g');
    expect(GoogleDriveService.extractFolderId('1F5m2t3uPxSlicE8PQW70xjf7FSC6345g')).toBe(
      '1F5m2t3uPxSlicE8PQW70xjf7FSC6345g',
    );
    expect(() => GoogleDriveService.extractFolderId('111095822767707137894')).toThrow();
  });

  it('signs and verifies public media proxy URLs for gdrive keys', async () => {
    const mockConfig = {
      get: (key: string, def?: any) => {
        const map: Record<string, any> = {
          RAILWAY_PUBLIC_DOMAIN: 'appvideo-test.up.railway.app',
          JWT_SECRET: 'unit_test_secret_32_chars_minimum',
          S3_ENDPOINT: 'http://localhost:9000',
          S3_BUCKET_NAME: 'social-media-assets',
        };
        return map[key] ?? def;
      },
    } as unknown as ConfigService;

    const mockDrive = {
      downloadFileBuffer: jest.fn().mockResolvedValue(Buffer.from('drive-mp4-bytes')),
      deleteFile: jest.fn().mockResolvedValue(undefined),
    } as unknown as GoogleDriveService;

    const storage = new StorageService(mockConfig, mockDrive);

    const url = storage.getPublicUrl('gdrive:u1:drv-999');
    expect(url).toMatch(/^https:\/\/appvideo-test\.up\.railway\.app\/api\/media\/public\/[^/]+$/);

    const token = url.split('/api/media/public/')[1];
    expect(storage.verifyPublicMediaToken(token)).toEqual({ storageKey: 'gdrive:u1:drv-999' });
    expect(() => storage.verifyPublicMediaToken(token + 'tampered')).toThrow();

    const buf = await storage.getFileBuffer('gdrive:u1:drv-999');
    expect(buf.toString()).toBe('drive-mp4-bytes');
    expect(mockDrive.downloadFileBuffer).toHaveBeenCalledWith('drv-999', 'u1');

    await storage.deleteFile('gdrive:u1:drv-999');
    expect(mockDrive.deleteFile).toHaveBeenCalledWith('drv-999', 'u1');
  });
});

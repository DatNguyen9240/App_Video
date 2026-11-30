import React, { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
  getMediaList,
  uploadMediaFile,
  deleteMediaItem,
  getStudioVideos,
  importStudioVideo,
  toggleStudioVideoPublished,
} from '../api/client';
import {
  UploadCloud,
  Trash2,
  Video,
  Image as ImageIcon,
  ExternalLink,
  HardDrive,
  Film,
  X,
  Check,
  Loader2,
  Clock,
  CheckCircle2,
} from 'lucide-react';

export const MediaLibrary: React.FC = () => {
  const queryClient = useQueryClient();
  const [isUploading, setIsUploading] = useState(false);
  const [isStudioModalOpen, setIsStudioModalOpen] = useState(false);
  const [importingFileName, setImportingFileName] = useState<string | null>(null);
  const [studioFilterTab, setStudioFilterTab] = useState<'UNPUBLISHED' | 'PUBLISHED' | 'ALL'>('UNPUBLISHED');

  const { data, isLoading } = useQuery({
    queryKey: ['media-library'],
    queryFn: () => getMediaList(),
  });

  const { data: studioVideos, isLoading: isLoadingStudio } = useQuery({
    queryKey: ['studio-videos'],
    queryFn: getStudioVideos,
  });

  const togglePublishMutation = useMutation({
    mutationFn: ({ fileName, isPublished }: { fileName: string; isPublished: boolean }) =>
      toggleStudioVideoPublished(fileName, isPublished),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['studio-videos'] });
    },
  });

  const unpublishedCount = (studioVideos || []).filter((v: any) => !v.isPublished).length;
  const publishedCount = (studioVideos || []).filter((v: any) => v.isPublished).length;

  const filteredStudioVideos = (studioVideos || []).filter((v: any) => {
    if (studioFilterTab === 'UNPUBLISHED') return !v.isPublished;
    if (studioFilterTab === 'PUBLISHED') return v.isPublished;
    return true;
  });

  const deleteMutation = useMutation({
    mutationFn: deleteMediaItem,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['media-library'] }),
  });

  const handleUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;

    setIsUploading(true);
    try {
      await uploadMediaFile(file);
      queryClient.invalidateQueries({ queryKey: ['media-library'] });
    } catch (err: any) {
      alert(`Upload failed: ${err.response?.data?.message || err.message}`);
    } finally {
      setIsUploading(false);
    }
  };

  const handleImportStudioVideo = async (fileName: string) => {
    setImportingFileName(fileName);
    try {
      await importStudioVideo(fileName);
      queryClient.invalidateQueries({ queryKey: ['media-library'] });
    } catch (err: any) {
      alert(`Lỗi import video: ${err.response?.data?.message || err.message}`);
    } finally {
      setImportingFileName(null);
    }
  };

  return (
    <div className="space-y-6 max-w-7xl mx-auto">
      {/* ─── HEADER ───────────────────────────────────────────────────────── */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h2 className="text-2xl font-bold text-slate-900 tracking-tight">Media Asset Library</h2>
          <p className="text-sm text-slate-500 mt-1">
            Store, preview, and reuse videos and images in MinIO / S3 storage.
          </p>
        </div>

        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => setIsStudioModalOpen(true)}
            className="inline-flex items-center gap-2 px-4 py-2.5 rounded-lg border border-indigo-200 bg-indigo-50 hover:bg-indigo-100 text-indigo-700 text-xs font-semibold shadow-xs transition-all"
          >
            <Film className="w-4 h-4 text-indigo-600" />
            <span>Đồng bộ từ Studio ({studioVideos?.length ?? 0} video)</span>
          </button>

          <label className="inline-flex items-center gap-2 px-4 py-2.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-semibold shadow-sm transition-all cursor-pointer">
            <UploadCloud className="w-4 h-4" />
            <span>{isUploading ? 'Uploading to S3...' : 'Upload Media File'}</span>
            <input
              type="file"
              accept="image/*,video/*"
              onChange={handleUpload}
              disabled={isUploading}
              className="hidden"
            />
          </label>
        </div>
      </div>

      {/* ─── MEDIA GRID ───────────────────────────────────────────────────── */}
      {isLoading ? (
        <div className="p-16 text-center text-slate-400 text-sm">Loading media library...</div>
      ) : !data?.data || data.data.length === 0 ? (
        <div className="bg-white rounded-xl border border-dashed border-slate-200 p-16 text-center">
          <HardDrive className="w-12 h-12 text-slate-300 mx-auto mb-3" />
          <h4 className="font-semibold text-slate-700 text-sm">No media files uploaded</h4>
          <p className="text-xs text-slate-400 max-w-sm mx-auto mt-1 mb-4">
            Upload videos or images to MinIO/S3 storage to attach them to Facebook and YouTube campaigns.
          </p>
        </div>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-5">
          {data.data.map((item: any) => {
            const isVideo = item.mimeType?.startsWith('video/');
            return (
              <div
                key={item.id}
                className="bg-white rounded-xl border border-slate-200 shadow-sm overflow-hidden group hover:shadow-md transition-all flex flex-col"
              >
                <div className="aspect-video bg-slate-900 relative overflow-hidden flex items-center justify-center">
                  {isVideo ? (
                    <video src={item.url} className="w-full h-full object-cover" />
                  ) : (
                    <img src={item.url} alt="" className="w-full h-full object-cover" />
                  )}
                  <span className="absolute top-2 left-2 px-2 py-0.5 rounded bg-black/60 text-white text-[10px] font-semibold uppercase backdrop-blur-sm">
                    {isVideo ? 'Video' : 'Image'}
                  </span>
                </div>

                <div className="p-4 flex-1 flex flex-col justify-between">
                  <div>
                    <h4 className="font-bold text-xs text-slate-900 truncate" title={item.originalName}>
                      {item.originalName}
                    </h4>
                    <p className="text-[11px] text-slate-400 mt-0.5">
                      {(item.fileSize / 1024 / 1024).toFixed(2)} MB • {item.mimeType}
                    </p>
                  </div>

                  <div className="flex items-center justify-between pt-3 mt-3 border-t border-slate-100">
                    <a
                      href={item.url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-xs text-indigo-600 hover:text-indigo-700 font-medium flex items-center gap-1"
                    >
                      View <ExternalLink className="w-3 h-3" />
                    </a>
                    <button
                      onClick={() => {
                        if (confirm(`Delete ${item.originalName}?`)) {
                          deleteMutation.mutate(item.id);
                        }
                      }}
                      className="p-1 rounded text-slate-400 hover:text-rose-600 transition-colors"
                      title="Delete File"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* ─── STUDIO VIDEOS SYNC MODAL ──────────────────────────────────────── */}
      {isStudioModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-sm animate-in fade-in duration-200">
          <div className="bg-white rounded-2xl border border-slate-200 shadow-2xl max-w-4xl w-full max-h-[85vh] flex flex-col overflow-hidden">
            <div className="px-6 py-4 border-b border-slate-100 flex items-center justify-between bg-slate-50/50">
              <div>
                <h3 className="font-bold text-base text-slate-900 flex items-center gap-2">
                  <Film className="w-5 h-5 text-indigo-600" />
                  Kho Video Studio Trong Máy (output/final)
                </h3>
                <p className="text-xs text-slate-500 mt-0.5">
                  Phân loại rõ ràng video Đã đăng và Chưa đăng để nạp vào kho lưu trữ S3/MinIO
                </p>
              </div>
              <button
                type="button"
                onClick={() => setIsStudioModalOpen(false)}
                className="p-1.5 rounded-lg text-slate-400 hover:text-slate-600 hover:bg-slate-100 transition-colors"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            {/* Filter Tabs */}
            <div className="px-6 py-2.5 bg-slate-100/70 border-b border-slate-200 flex items-center justify-between gap-3">
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setStudioFilterTab('UNPUBLISHED')}
                  className={`px-3 py-1.5 rounded-lg text-xs font-bold transition-all flex items-center gap-1.5 ${
                    studioFilterTab === 'UNPUBLISHED'
                      ? 'bg-amber-500 text-white shadow-xs'
                      : 'bg-white text-slate-600 hover:bg-slate-200 border border-slate-200'
                  }`}
                >
                  <Clock className="w-3.5 h-3.5" />
                  <span>Chưa đăng ({unpublishedCount})</span>
                </button>
                <button
                  type="button"
                  onClick={() => setStudioFilterTab('PUBLISHED')}
                  className={`px-3 py-1.5 rounded-lg text-xs font-bold transition-all flex items-center gap-1.5 ${
                    studioFilterTab === 'PUBLISHED'
                      ? 'bg-emerald-600 text-white shadow-xs'
                      : 'bg-white text-slate-600 hover:bg-slate-200 border border-slate-200'
                  }`}
                >
                  <CheckCircle2 className="w-3.5 h-3.5" />
                  <span>Đã đăng ({publishedCount})</span>
                </button>
                <button
                  type="button"
                  onClick={() => setStudioFilterTab('ALL')}
                  className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-all ${
                    studioFilterTab === 'ALL'
                      ? 'bg-slate-900 text-white shadow-xs'
                      : 'bg-white text-slate-600 hover:bg-slate-200 border border-slate-200'
                  }`}
                >
                  Tất cả ({studioVideos?.length ?? 0})
                </button>
              </div>
            </div>

            <div className="p-6 overflow-y-auto flex-1">
              {isLoadingStudio ? (
                <div className="py-20 text-center text-slate-400 text-sm flex flex-col items-center gap-3">
                  <Loader2 className="w-8 h-8 animate-spin text-indigo-600" />
                  <span>Đang quét danh sách video trong output/final...</span>
                </div>
              ) : !filteredStudioVideos || filteredStudioVideos.length === 0 ? (
                <div className="py-16 text-center text-slate-400">
                  <Film className="w-12 h-12 text-slate-300 mx-auto mb-2" />
                  <p className="font-medium text-slate-600 text-sm">
                    {studioFilterTab === 'UNPUBLISHED'
                      ? 'Toàn bộ video trong máy đều đã được đánh dấu đăng.'
                      : studioFilterTab === 'PUBLISHED'
                      ? 'Chưa có video nào được ghi nhận đã đăng.'
                      : 'Chưa có video nào trong output/final.'}
                  </p>
                  <p className="text-xs mt-1">Hãy render video từ Web Studio (port 5000) hoặc main.py trước.</p>
                </div>
              ) : (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  {filteredStudioVideos.map((item: any) => {
                    const isImporting = importingFileName === item.fileName;
                    return (
                      <div
                        key={item.fileName}
                        className={`rounded-xl border p-3.5 transition-all bg-white flex flex-col justify-between space-y-3 ${
                          item.isPublished
                            ? 'border-emerald-200 bg-emerald-50/20 shadow-xs'
                            : 'border-slate-200 hover:border-indigo-300 hover:shadow-md'
                        }`}
                      >
                        <div className="flex gap-3">
                          <div className="w-24 h-32 rounded-lg bg-slate-900 shrink-0 overflow-hidden relative border border-slate-200">
                            {item.thumbnailUrl ? (
                              <img
                                src={item.thumbnailUrl}
                                alt=""
                                className="w-full h-full object-cover"
                              />
                            ) : (
                              <video
                                src={item.videoUrl}
                                className="w-full h-full object-cover"
                              />
                            )}
                            <span className="absolute bottom-1 right-1 px-1.5 py-0.5 rounded bg-black/70 text-white text-[9px] font-bold">
                              {(item.fileSize / 1024 / 1024).toFixed(1)}MB
                            </span>
                          </div>

                          <div className="flex-1 min-w-0 flex flex-col justify-between">
                            <div>
                              <div className="flex items-center justify-between gap-1 mb-1">
                                {item.isPublished ? (
                                  <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800 text-[10px] font-bold">
                                    <CheckCircle2 className="w-3 h-3 text-emerald-600" />
                                    Đã đăng
                                  </span>
                                ) : (
                                  <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-100 text-amber-800 text-[10px] font-bold">
                                    <Clock className="w-3 h-3 text-amber-600" />
                                    Chưa đăng
                                  </span>
                                )}

                                <button
                                  type="button"
                                  onClick={() =>
                                    togglePublishMutation.mutate({
                                      fileName: item.fileName,
                                      isPublished: !item.isPublished,
                                    })
                                  }
                                  className="text-[10px] text-slate-400 hover:text-indigo-600 underline"
                                  title="Đổi trạng thái thủ công"
                                >
                                  {item.isPublished ? 'Đổi sang Chưa đăng' : 'Đánh dấu Đã đăng'}
                                </button>
                              </div>

                              <h4
                                className="font-bold text-xs text-slate-900 truncate"
                                title={item.fileName}
                              >
                                {item.fileName}
                              </h4>
                              <p className="text-[10px] text-slate-400 mt-0.5">
                                {new Date(item.createdAt).toLocaleString('vi-VN')}
                              </p>
                              {item.publishedPlatforms?.length > 0 && (
                                <p className="text-[10px] text-emerald-700 font-semibold mt-0.5">
                                  Kênh: {item.publishedPlatforms.join(', ')}
                                </p>
                              )}
                              {item.caption && (
                                <p className="text-[11px] text-slate-600 line-clamp-3 mt-1.5 bg-slate-50 p-1.5 rounded border border-slate-100">
                                  {item.caption}
                                </p>
                              )}
                            </div>
                          </div>
                        </div>

                        <button
                          type="button"
                          onClick={() => handleImportStudioVideo(item.fileName)}
                          disabled={isImporting}
                          className={`w-full py-2 px-3 rounded-lg text-white text-xs font-semibold flex items-center justify-center gap-1.5 shadow-sm transition-colors ${
                            item.isPublished
                              ? 'bg-slate-700 hover:bg-slate-800'
                              : 'bg-indigo-600 hover:bg-indigo-700'
                          }`}
                        >
                          {isImporting ? (
                            <>
                              <Loader2 className="w-3.5 h-3.5 animate-spin" />
                              <span>Đang nạp vào kho...</span>
                            </>
                          ) : (
                            <>
                              <Check className="w-3.5 h-3.5" />
                              <span>Nạp vào Thư viện Media</span>
                            </>
                          )}
                        </button>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

import React, { useState, useEffect } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import {
  getSocialAccounts,
  createContent,
  uploadMediaFile,
  getStudioVideos,
  importStudioVideo,
  toggleStudioVideoPublished,
} from '../api/client';
import {
  Send,
  Calendar,
  Save,
  UploadCloud,
  X,
  Share2,
  Check,
  Video,
  Image as ImageIcon,
  ThumbsUp,
  MessageCircle,
  Share,
  Play,
  Film,
  Sparkles,
  Loader2,
  CheckCircle2,
  Clock,
  RotateCcw,
} from 'lucide-react';

export const CreatePost: React.FC = () => {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  // Form State
  const [selectedPlatforms, setSelectedPlatforms] = useState<string[]>(['FACEBOOK', 'YOUTUBE']);
  const [selectedAccountIds, setSelectedAccountIds] = useState<string[]>([]);
  const [title, setTitle] = useState('');
  const [caption, setCaption] = useState('');
  const [description, setDescription] = useState('');
  const [hashtags, setHashtags] = useState('#video #trending #shorts');
  const [syncDescriptionWithCaption, setSyncDescriptionWithCaption] = useState(true);
  const [isScheduled, setIsScheduled] = useState(false);
  const [scheduledAt, setScheduledAt] = useState('');

  // Media State
  const [uploadedMedia, setUploadedMedia] = useState<any[]>([]);
  const [isUploading, setIsUploading] = useState(false);
  const [isStudioModalOpen, setIsStudioModalOpen] = useState(false);
  const [importingFileName, setImportingFileName] = useState<string | null>(null);

  // Studio generated videos query
  const [studioFilterTab, setStudioFilterTab] = useState<'UNPUBLISHED' | 'PUBLISHED' | 'ALL'>('UNPUBLISHED');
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

  // Preview Tab
  const [previewTab, setPreviewTab] = useState<'FACEBOOK' | 'YOUTUBE' | 'TIKTOK'>('FACEBOOK');

  // Load connected accounts
  const { data: accounts } = useQuery({
    queryKey: ['social-accounts'],
    queryFn: getSocialAccounts,
  });

  const createMutation = useMutation({
    mutationFn: createContent,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['contents'] });
      queryClient.invalidateQueries({ queryKey: ['dashboard-overview'] });
      navigate('/content');
    },
    onError: (err: any) => {
      alert(`Publishing error: ${err.response?.data?.message || err.message}`);
    },
  });

  const handleFileUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;

    setIsUploading(true);
    try {
      const media = await uploadMediaFile(file);
      setUploadedMedia((prev) => [...prev, media]);
    } catch (err: any) {
      alert(`Upload failed: ${err.response?.data?.message || err.message}`);
    } finally {
      setIsUploading(false);
    }
  };

  const [hasAutoLoaded, setHasAutoLoaded] = useState(false);

  const handleSelectStudioVideo = async (videoItem: any) => {
    // 1. Immediately prefill Title, Caption, Hashtags from video metadata (0ms delay)
    if (videoItem.caption) {
      let extractedTitle = '';
      let extractedCaption = videoItem.caption;
      let extractedHashtags = '';

      const titleMatch = videoItem.caption.match(/🎬\s*TIÊU ĐỀ:\s*([^\r\n]+)/i);
      if (titleMatch) {
        extractedTitle = titleMatch[1].trim();
      }

      const captionMatch = videoItem.caption.match(/📝\s*CAPTION[^\r\n:]*:\s*([\s\S]*?)(?=🏷️\s*HASHTAGS:|$)/i);
      if (captionMatch && captionMatch[1].trim()) {
        extractedCaption = captionMatch[1].trim();
      }

      const tagMatch = videoItem.caption.match(/🏷️\s*HASHTAGS:\s*([\s\S]*)/i);
      if (tagMatch && tagMatch[1].trim()) {
        extractedHashtags = tagMatch[1].trim().replace(/[\r\n]+/g, ' ');
      }

      if (extractedTitle) {
        setTitle(extractedTitle.slice(0, 100));
      } else {
        setTitle(videoItem.fileName.replace(/\.mp4$/i, '').replace(/_/g, ' ').slice(0, 100));
      }

      if (extractedCaption) {
        setCaption(extractedCaption);
        if (syncDescriptionWithCaption) {
          setDescription(extractedCaption);
        }
      }

      if (extractedHashtags) {
        setHashtags(extractedHashtags);
      }
    } else {
      setTitle(videoItem.fileName.replace(/\.mp4$/i, '').replace(/_/g, ' ').slice(0, 100));
    }

    // Set immediate preview media so preview and thumbnail show without waiting
    const tempMedia = {
      id: '',
      isPendingImport: true,
      originalName: videoItem.fileName,
      mimeType: 'video/mp4',
      fileSize: videoItem.fileSize || 0,
      url: videoItem.videoUrl,
      thumbnailUrl: videoItem.thumbnailUrl,
    };
    setUploadedMedia([tempMedia]);
    setIsStudioModalOpen(false);

    // 2. Perform fast background registration to attach valid Media ID for publishing
    setImportingFileName(videoItem.fileName);
    try {
      const media = await importStudioVideo(videoItem.fileName);
      setUploadedMedia([media]);
    } catch (err: any) {
      alert(`Lỗi chuẩn bị video: ${err.response?.data?.message || err.message}`);
      setUploadedMedia([]);
    } finally {
      setImportingFileName(null);
    }
  };

  // Auto-load latest unpublished video on first load if form is empty
  useEffect(() => {
    if (!hasAutoLoaded && studioVideos && studioVideos.length > 0) {
      const targetVideo = studioVideos.find((v: any) => !v.isPublished) || studioVideos[0];
      if (targetVideo && uploadedMedia.length === 0 && !title && !caption) {
        setHasAutoLoaded(true);
        handleSelectStudioVideo(targetVideo);
      }
    }
  }, [studioVideos, hasAutoLoaded]);

  const togglePlatform = (p: string) => {
    setSelectedPlatforms((prev) =>
      prev.includes(p) ? prev.filter((item) => item !== p) : [...prev, p],
    );
  };

  const toggleAccount = (id: string) => {
    setSelectedAccountIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    );
  };

  const handleCaptionChange = (val: string) => {
    setCaption(val);
    if (syncDescriptionWithCaption) {
      setDescription(val);
    }
  };

  const handleSubmit = (action: 'publish' | 'schedule' | 'draft') => {
    if (importingFileName) {
      alert('Video đang được chuẩn bị và đồng bộ. Vui lòng đợi trong giây lát rồi bấm lại.');
      return;
    }

    const validMedia = uploadedMedia.filter((m) => m.id && !m.isPendingImport);
    if (validMedia.length === 0) {
      alert('Vui lòng chọn hoặc đợi video gắn hoàn tất trước khi đăng.');
      return;
    }

    if (selectedPlatforms.length === 0) {
      alert('Vui lòng chọn ít nhất một nền tảng muốn đăng (Facebook hoặc YouTube).');
      return;
    }

    if (action === 'schedule' && !scheduledAt) {
      alert('Vui lòng chọn thời gian hẹn giờ trong tương lai.');
      return;
    }

    createMutation.mutate({
      title,
      caption,
      description,
      hashtags,
      targetPlatforms: selectedPlatforms,
      targetAccountIds: selectedAccountIds.length > 0 ? selectedAccountIds : undefined,
      mediaIds: validMedia.map((m) => m.id),
      scheduledAt: action === 'schedule' ? scheduledAt : undefined,
      publishImmediately: action === 'publish',
    });
  };

  const activeFacebookAccount = accounts?.find(
    (a: any) => a.platform === 'FACEBOOK' && (selectedAccountIds.length === 0 || selectedAccountIds.includes(a.id)),
  );

  const activeYouTubeAccount = accounts?.find(
    (a: any) => a.platform === 'YOUTUBE' && (selectedAccountIds.length === 0 || selectedAccountIds.includes(a.id)),
  );

  const activeTikTokAccount = accounts?.find(
    (a: any) => a.platform === 'TIKTOK' && (selectedAccountIds.length === 0 || selectedAccountIds.includes(a.id)),
  );

  const activeMedia = uploadedMedia[0];
  const isVideo = activeMedia?.mimeType?.startsWith('video/');

  return (
    <div className="max-w-7xl mx-auto space-y-6">
      <div>
        <h2 className="text-2xl font-bold text-slate-900 tracking-tight">Create & Schedule Post</h2>
        <p className="text-sm text-slate-500 mt-1">
          Compose multi-platform content with live, platform-accurate Facebook & YouTube previews.
        </p>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-8 items-start">
        {/* ─── LEFT: FORM EDITOR (7 COLS) ─────────────────────────────────── */}
        <div className="lg:col-span-7 bg-white rounded-xl border border-slate-200 shadow-sm p-6 space-y-6">
          {/* Quick Studio Sync Banner */}
          <div className="p-4 rounded-xl border border-indigo-200/90 bg-gradient-to-r from-indigo-50/90 via-purple-50/60 to-slate-50 flex items-center justify-between gap-3 shadow-xs">
            <div className="flex items-center gap-3 min-w-0">
              <div className="w-9 h-9 rounded-lg bg-indigo-600 text-white flex items-center justify-center shrink-0 shadow-xs">
                <Film className="w-5 h-5" />
              </div>
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-bold text-slate-900 truncate">
                    {activeMedia?.originalName ? activeMedia.originalName : 'Tự động lấy video từ Studio'}
                  </span>
                  <span className="px-2 py-0.5 rounded-full bg-amber-100 text-amber-800 text-[10px] font-bold shrink-0">
                    {unpublishedCount} video chưa đăng
                  </span>
                </div>
                <p className="text-[11px] text-slate-500 truncate mt-0.5">
                  {title ? `Tiêu đề: ${title}` : 'Đã tự động điền Tiêu đề, Caption và Video'}
                </p>
              </div>
            </div>

            <button
              type="button"
              onClick={() => setIsStudioModalOpen(true)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-semibold shadow-xs transition-colors shrink-0"
            >
              <Sparkles className="w-3.5 h-3.5" />
              <span>Đổi video khác ({studioVideos?.length ?? 0})</span>
            </button>
          </div>

          {/* Target Platforms */}
          <div>
            <label className="block text-xs font-semibold text-slate-700 uppercase tracking-wider mb-2.5">
              1. Target Platforms
            </label>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              <button
                type="button"
                onClick={() => togglePlatform('FACEBOOK')}
                className={`flex items-center gap-2.5 p-3 rounded-lg border text-sm font-semibold transition-all ${
                  selectedPlatforms.includes('FACEBOOK')
                    ? 'border-[#1877F2] bg-blue-50/60 text-[#1877F2] ring-2 ring-[#1877F2]/20'
                    : 'border-slate-200 text-slate-600 hover:bg-slate-50'
                }`}
              >
                <span className="w-6 h-6 rounded bg-[#1877F2] text-white flex items-center justify-center text-xs font-bold shrink-0">
                  f
                </span>
                <span className="truncate">Facebook</span>
                {selectedPlatforms.includes('FACEBOOK') && <Check className="w-4 h-4 ml-auto shrink-0" />}
              </button>

              <button
                type="button"
                onClick={() => togglePlatform('THREADS')}
                className={`flex items-center gap-2.5 p-3 rounded-lg border text-sm font-semibold transition-all ${
                  selectedPlatforms.includes('THREADS')
                    ? 'border-black bg-neutral-100 text-black ring-2 ring-black/20'
                    : 'border-slate-200 text-slate-600 hover:bg-slate-50'
                }`}
              >
                <span className="w-6 h-6 rounded bg-black text-white flex items-center justify-center text-xs font-bold shrink-0">
                  @
                </span>
                <span className="truncate">Threads</span>
                {selectedPlatforms.includes('THREADS') && <Check className="w-4 h-4 ml-auto shrink-0" />}
              </button>

              <button
                type="button"
                onClick={() => togglePlatform('TIKTOK')}
                className={`flex items-center gap-2.5 p-3 rounded-lg border text-sm font-semibold transition-all ${
                  selectedPlatforms.includes('TIKTOK')
                    ? 'border-neutral-900 bg-neutral-900 text-[#00f2fe] ring-2 ring-neutral-800'
                    : 'border-slate-200 text-slate-600 hover:bg-slate-50'
                }`}
              >
                <span className="w-6 h-6 rounded bg-black text-[#fe2c55] flex items-center justify-center text-xs font-bold border border-neutral-700 shrink-0">
                  ♪
                </span>
                <span className="truncate">TikTok</span>
                {selectedPlatforms.includes('TIKTOK') && <Check className="w-4 h-4 ml-auto shrink-0 text-white" />}
              </button>

              <button
                type="button"
                onClick={() => togglePlatform('YOUTUBE')}
                className={`flex items-center gap-2.5 p-3 rounded-lg border text-sm font-semibold transition-all ${
                  selectedPlatforms.includes('YOUTUBE')
                    ? 'border-[#FF0000] bg-red-50/60 text-[#FF0000] ring-2 ring-[#FF0000]/20'
                    : 'border-slate-200 text-slate-600 hover:bg-slate-50'
                }`}
              >
                <span className="w-6 h-6 rounded bg-[#FF0000] text-white flex items-center justify-center text-xs font-bold shrink-0">
                  ▶
                </span>
                <span className="truncate">YouTube</span>
                {selectedPlatforms.includes('YOUTUBE') && <Check className="w-4 h-4 ml-auto shrink-0" />}
              </button>
            </div>
          </div>

          {/* Account Selector */}
          {accounts && accounts.length > 0 && (
            <div>
              <div className="flex items-center justify-between mb-2">
                <label className="block text-xs font-semibold text-slate-700 uppercase tracking-wider">
                  Target Accounts ({accounts.filter((a: any) => selectedPlatforms.includes(a.platform)).length} available)
                </label>
                <span className="text-[11px] text-slate-400">Bấm để chọn/bỏ chọn tài khoản</span>
              </div>
              <div className="flex flex-wrap gap-2">
                {accounts
                  .filter((a: any) => selectedPlatforms.includes(a.platform))
                  .map((acc: any) => {
                    const isSelected = selectedAccountIds.includes(acc.id) || selectedAccountIds.length === 0;
                    const isFB = acc.platform === 'FACEBOOK';
                    const isYT = acc.platform === 'YOUTUBE';
                    const isTikTok = acc.platform === 'TIKTOK';
                    return (
                      <button
                        key={acc.id}
                        type="button"
                        onClick={() => toggleAccount(acc.id)}
                        className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs font-medium border transition-all ${
                          isSelected
                            ? 'bg-slate-900 text-white border-slate-900 shadow-sm'
                            : 'bg-white text-slate-500 border-slate-200 hover:bg-slate-50 opacity-60'
                        }`}
                      >
                        <span
                          className={`w-4 h-4 rounded text-[9px] font-black flex items-center justify-center shrink-0 ${
                            isFB
                              ? 'bg-[#1877F2] text-white'
                              : isYT
                              ? 'bg-[#FF0000] text-white'
                              : isTikTok
                              ? 'bg-black text-[#00f2fe]'
                              : 'bg-slate-700 text-white'
                          }`}
                        >
                          {isFB ? 'f' : isYT ? '▶' : isTikTok ? '♪' : '@'}
                        </span>
                        <img src={acc.avatarUrl} alt="" className="w-4 h-4 rounded-full object-cover" />
                        <span className="font-semibold">{acc.accountName}</span>
                        <span
                          className={`text-[9px] px-1.5 py-0.5 rounded font-bold uppercase tracking-wider ${
                            isSelected
                              ? isFB
                                ? 'bg-blue-600/60 text-blue-100'
                                : isYT
                                ? 'bg-red-600/60 text-red-100'
                                : 'bg-slate-700 text-slate-200'
                              : 'bg-slate-100 text-slate-500'
                          }`}
                        >
                          {isFB ? 'Facebook Page' : isYT ? 'YouTube Channel' : acc.platform}
                        </span>
                        {isSelected && <Check className="w-3.5 h-3.5 ml-1 text-emerald-400 shrink-0" />}
                      </button>
                    );
                  })}
              </div>
            </div>
          )}

          {/* Content Title */}
          <div>
            <label className="block text-xs font-semibold text-slate-700 uppercase tracking-wider mb-1.5">
              Post Title <span className="text-slate-400 font-normal">(Used for YouTube title & FB video header, max 100 chars)</span>
            </label>
            <input
              type="text"
              value={title}
              maxLength={100}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g. 5 Tech Secrets You Must Know in 2026 #Shorts"
              className="w-full px-3.5 py-2.5 rounded-lg border border-slate-200 text-sm text-slate-900 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-600"
            />
            <div className="text-right text-[11px] text-slate-400 mt-1">{title.length}/100</div>
          </div>

          {/* Caption / Primary Text */}
          <div>
            <label className="block text-xs font-semibold text-slate-700 uppercase tracking-wider mb-1.5">
              Caption / Primary Text <span className="text-slate-400 font-normal">(Main text for Facebook feed post)</span>
            </label>
            <textarea
              rows={4}
              value={caption}
              onChange={(e) => handleCaptionChange(e.target.value)}
              placeholder="Write your engaging post copy here..."
              className="w-full px-3.5 py-2.5 rounded-lg border border-slate-200 text-sm text-slate-900 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-600"
            />
          </div>

          {/* YouTube Description */}
          {selectedPlatforms.includes('YOUTUBE') && (
            <div>
              <div className="flex items-center justify-between mb-1.5">
                <label className="text-xs font-semibold text-slate-700 uppercase tracking-wider">
                  YouTube Description <span className="text-slate-400 font-normal">(Max 5,000 chars)</span>
                </label>
                <label className="text-xs text-indigo-600 flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={syncDescriptionWithCaption}
                    onChange={(e) => setSyncDescriptionWithCaption(e.target.checked)}
                    className="rounded text-indigo-600 focus:ring-indigo-500"
                  />
                  Sync with caption
                </label>
              </div>
              <textarea
                rows={3}
                value={description}
                disabled={syncDescriptionWithCaption}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="Detailed YouTube description box text..."
                className={`w-full px-3.5 py-2.5 rounded-lg border border-slate-200 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-600 ${
                  syncDescriptionWithCaption ? 'bg-slate-50 text-slate-500' : 'text-slate-900'
                }`}
              />
            </div>
          )}

          {/* Hashtags */}
          <div>
            <label className="block text-xs font-semibold text-slate-700 uppercase tracking-wider mb-1.5">
              Hashtags / Video Tags
            </label>
            <input
              type="text"
              value={hashtags}
              onChange={(e) => setHashtags(e.target.value)}
              placeholder="#viral #technology #reels #shorts"
              className="w-full px-3.5 py-2 rounded-lg border border-slate-200 text-sm text-slate-900 focus:outline-none focus:ring-2 focus:ring-indigo-500/20 focus:border-indigo-600"
            />
          </div>

          {/* Media Attachments */}
          <div>
            <label className="block text-xs font-semibold text-slate-700 uppercase tracking-wider mb-1.5">
              Media Attachment <span className="text-slate-400 font-normal">(Images or Video - stored in S3/MinIO)</span>
            </label>

            {/* Quick Pick from Studio Videos */}
            {uploadedMedia.length === 0 && (
              <div className="mb-3">
                <button
                  type="button"
                  onClick={() => setIsStudioModalOpen(true)}
                  className="w-full flex items-center justify-between p-3.5 rounded-xl border border-indigo-200 bg-gradient-to-r from-indigo-50/80 to-purple-50/80 hover:from-indigo-100/90 hover:to-purple-100/90 transition-all shadow-xs text-left group"
                >
                  <div className="flex items-center gap-3">
                    <div className="w-9 h-9 rounded-lg bg-indigo-600 text-white flex items-center justify-center shadow-xs">
                      <Film className="w-5 h-5" />
                    </div>
                    <div>
                      <div className="flex items-center gap-2">
                        <span className="text-xs font-bold text-indigo-950">Chọn video đã tạo từ Studio</span>
                        <span className="px-2 py-0.5 rounded-full bg-indigo-200/70 text-indigo-800 text-[10px] font-bold">
                          {studioVideos?.length ?? 0} video có sẵn
                        </span>
                      </div>
                      <p className="text-[11px] text-slate-500 mt-0.5">
                        Tự động điền Tiêu đề, Caption và gắn Video từ thư mục output/final
                      </p>
                    </div>
                  </div>
                  <Sparkles className="w-4 h-4 text-indigo-600 group-hover:scale-110 transition-transform" />
                </button>
              </div>
            )}

            {uploadedMedia.length === 0 ? (
              <label className="border-2 border-dashed border-slate-200 rounded-xl p-8 flex flex-col items-center justify-center text-center cursor-pointer hover:border-indigo-400 hover:bg-indigo-50/20 transition-all">
                <UploadCloud className="w-8 h-8 text-slate-400 mb-2" />
                <span className="text-xs font-semibold text-slate-700">
                  {isUploading ? 'Uploading to S3/MinIO...' : 'Click or drop video / image here'}
                </span>
                <span className="text-[11px] text-slate-400 mt-1">
                  Supports MP4, MOV, WebM (up to 1GB) and JPEG, PNG (up to 50MB)
                </span>
                <input
                  type="file"
                  accept="image/*,video/*"
                  onChange={handleFileUpload}
                  disabled={isUploading}
                  className="hidden"
                />
              </label>
            ) : (
              <div className="flex items-center gap-3 p-3 rounded-lg border border-slate-200 bg-slate-50">
                {isVideo ? (
                  <Video className="w-8 h-8 text-indigo-600 shrink-0" />
                ) : (
                  <ImageIcon className="w-8 h-8 text-indigo-600 shrink-0" />
                )}
                <div className="truncate flex-1">
                  <p className="text-xs font-semibold text-slate-800 truncate">{activeMedia.originalName}</p>
                  <p className="text-[11px] text-slate-400">
                    {activeMedia.isPendingImport || importingFileName ? (
                      <span className="text-amber-600 font-semibold flex items-center gap-1.5 animate-pulse">
                        <Loader2 className="w-3 h-3 animate-spin shrink-0" />
                        Đang chuẩn bị & đồng bộ video...
                      </span>
                    ) : (
                      `${((activeMedia.fileSize || 0) / 1024 / 1024).toFixed(2)} MB • ${activeMedia.mimeType}`
                    )}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setUploadedMedia([])}
                  className="p-1 rounded text-slate-400 hover:text-rose-600"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
            )}
          </div>

          {/* Scheduling Toggle */}
          <div className="pt-2 border-t border-slate-100">
            <div className="flex items-center justify-between">
              <div>
                <span className="text-xs font-semibold text-slate-800">Schedule for Future Publishing</span>
                <p className="text-[11px] text-slate-400">Posts will automatically publish via Redis BullMQ</p>
              </div>
              <input
                type="checkbox"
                checked={isScheduled}
                onChange={(e) => setIsScheduled(e.target.checked)}
                className="w-4 h-4 text-indigo-600 rounded focus:ring-indigo-500"
              />
            </div>

            {isScheduled && (
              <div className="mt-3">
                <input
                  type="datetime-local"
                  value={scheduledAt}
                  onChange={(e) => setScheduledAt(e.target.value)}
                  className="px-3.5 py-2 rounded-lg border border-slate-200 text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-indigo-500/20"
                />
              </div>
            )}
          </div>

          {/* Bottom Actions */}
          <div className="flex items-center justify-between pt-4 border-t border-slate-100 gap-3">
            <button
              type="button"
              onClick={() => handleSubmit('draft')}
              disabled={createMutation.isPending || !!importingFileName}
              className="px-4 py-2 rounded-lg border border-slate-200 text-slate-700 text-xs font-semibold hover:bg-slate-50 transition-all flex items-center gap-1.5 disabled:opacity-50"
            >
              <Save className="w-3.5 h-3.5" />
              Save Draft
            </button>

            <div className="flex items-center gap-2">
              {isScheduled ? (
                <button
                  type="button"
                  onClick={() => handleSubmit('schedule')}
                  disabled={
                    createMutation.isPending ||
                    !!importingFileName ||
                    uploadedMedia.length === 0 ||
                    uploadedMedia.some((m) => m.isPendingImport)
                  }
                  className="px-5 py-2 rounded-lg bg-amber-600 hover:bg-amber-700 text-white text-xs font-semibold shadow-sm transition-all flex items-center gap-1.5 shadow-amber-500/20 disabled:opacity-50"
                >
                  {importingFileName ? (
                    <>
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      Đang chuẩn bị video...
                    </>
                  ) : (
                    <>
                      <Calendar className="w-3.5 h-3.5" />
                      Schedule Post
                    </>
                  )}
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => handleSubmit('publish')}
                  disabled={
                    createMutation.isPending ||
                    !!importingFileName ||
                    uploadedMedia.length === 0 ||
                    uploadedMedia.some((m) => m.isPendingImport)
                  }
                  className="px-5 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white text-xs font-semibold shadow-sm transition-all flex items-center gap-1.5 shadow-indigo-500/20 disabled:opacity-50"
                >
                  {importingFileName ? (
                    <>
                      <Loader2 className="w-3.5 h-3.5 animate-spin" />
                      Đang gắn video...
                    </>
                  ) : (
                    <>
                      <Send className="w-3.5 h-3.5" />
                      Publish Now
                    </>
                  )}
                </button>
              )}
            </div>
          </div>
        </div>

        {/* ─── RIGHT: LIVE PLATFORM PREVIEWS (5 COLS) ──────────────────────── */}
        <div className="lg:col-span-5 space-y-4">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-slate-500 uppercase tracking-wider">Live Platform Preview</span>
            <div className="flex rounded-lg border border-slate-200 bg-white p-0.5">
              <button
                type="button"
                onClick={() => setPreviewTab('FACEBOOK')}
                className={`px-3 py-1 rounded-md text-xs font-semibold transition-all ${
                  previewTab === 'FACEBOOK' ? 'bg-[#1877F2] text-white shadow-sm' : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                Facebook
              </button>
              <button
                type="button"
                onClick={() => setPreviewTab('TIKTOK')}
                className={`px-3 py-1 rounded-md text-xs font-semibold transition-all ${
                  previewTab === 'TIKTOK' ? 'bg-black text-[#00f2fe] shadow-sm' : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                TikTok
              </button>
              <button
                type="button"
                onClick={() => setPreviewTab('YOUTUBE')}
                className={`px-3 py-1 rounded-md text-xs font-semibold transition-all ${
                  previewTab === 'YOUTUBE' ? 'bg-[#FF0000] text-white shadow-sm' : 'text-slate-600 hover:text-slate-900'
                }`}
              >
                YouTube
              </button>
            </div>
          </div>

          {/* ─── FACEBOOK PREVIEW CARD ─────────────────────────────────────── */}
          {previewTab === 'FACEBOOK' && (
            <div className="bg-white rounded-xl border border-slate-200/90 shadow-sm overflow-hidden text-slate-900">
              {/* FB Card Header */}
              <div className="p-4 flex items-center gap-3">
                <img
                  src={activeFacebookAccount?.avatarUrl || 'https://via.placeholder.com/40'}
                  alt=""
                  className="w-10 h-10 rounded-full object-cover border border-slate-200"
                />
                <div>
                  <h4 className="text-xs font-bold leading-tight text-slate-900">
                    {activeFacebookAccount?.accountName || 'Your Facebook Page'}
                  </h4>
                  <p className="text-[11px] text-slate-500 flex items-center gap-1 mt-0.5">
                    Just now • <span>🌐 Public</span>
                  </p>
                </div>
              </div>

              {/* FB Post Text */}
              <div className="px-4 pb-3 text-xs leading-relaxed text-slate-800 whitespace-pre-wrap">
                {caption || 'What’s on your mind?'}
                {hashtags && <span className="text-blue-600 font-medium block mt-1">{hashtags}</span>}
              </div>

              {/* FB Media Preview */}
              {activeMedia ? (
                <div className="bg-slate-900 aspect-video flex items-center justify-center relative overflow-hidden">
                  {isVideo ? (
                    <div className="relative w-full h-full flex items-center justify-center bg-slate-950">
                      <video src={activeMedia.url} controls className="max-h-full max-w-full" />
                    </div>
                  ) : (
                    <img src={activeMedia.url} alt="" className="w-full h-full object-cover" />
                  )}
                </div>
              ) : (
                <div className="bg-slate-100 aspect-video flex flex-col items-center justify-center text-slate-400 text-xs border-y border-slate-100">
                  <ImageIcon className="w-8 h-8 mb-1 opacity-50" />
                  <span>Media attachment preview</span>
                </div>
              )}

              {/* FB Like/Comment/Share bar */}
              <div className="px-4 py-2 border-t border-slate-100 flex items-center justify-between text-xs text-slate-500 font-medium">
                <button className="flex-1 py-1.5 flex items-center justify-center gap-1.5 hover:bg-slate-50 rounded">
                  <ThumbsUp className="w-4 h-4" /> Like
                </button>
                <button className="flex-1 py-1.5 flex items-center justify-center gap-1.5 hover:bg-slate-50 rounded">
                  <MessageCircle className="w-4 h-4" /> Comment
                </button>
                <button className="flex-1 py-1.5 flex items-center justify-center gap-1.5 hover:bg-slate-50 rounded">
                  <Share className="w-4 h-4" /> Share
                </button>
              </div>
            </div>
          )}

          {/* ─── YOUTUBE PREVIEW CARD ──────────────────────────────────────── */}
          {previewTab === 'YOUTUBE' && (
            <div className="bg-white rounded-xl border border-slate-200/90 shadow-sm overflow-hidden text-slate-900">
              {/* YT Video Display */}
              <div className="bg-slate-950 aspect-video flex items-center justify-center relative overflow-hidden text-white">
                {activeMedia && isVideo ? (
                  <video src={activeMedia.url} controls className="max-h-full max-w-full" />
                ) : (
                  <div className="flex flex-col items-center justify-center text-slate-500 text-xs">
                    <Play className="w-12 h-12 mb-2 opacity-50" />
                    <span>YouTube Video Player</span>
                    <span className="text-[10px] text-slate-600 mt-1">Requires video attachment</span>
                  </div>
                )}
                {title.toLowerCase().includes('#shorts') && (
                  <span className="absolute top-2 left-2 bg-[#FF0000] text-white text-[10px] font-bold px-2 py-0.5 rounded shadow">
                    SHORTS
                  </span>
                )}
              </div>

              {/* YT Meta Info */}
              <div className="p-4 space-y-3">
                <h4 className="font-bold text-sm text-slate-900 leading-snug">
                  {title || 'Untitled YouTube Video'}
                </h4>

                <div className="flex items-center justify-between gap-3 pt-2 border-t border-slate-100">
                  <div className="flex items-center gap-2.5">
                    <img
                      src={activeYouTubeAccount?.avatarUrl || 'https://via.placeholder.com/36'}
                      alt=""
                      className="w-8 h-8 rounded-full border border-slate-200 object-cover"
                    />
                    <div>
                      <p className="text-xs font-bold text-slate-900 leading-tight">
                        {activeYouTubeAccount?.accountName || 'Your Channel'}
                      </p>
                      <p className="text-[10px] text-slate-400">10.5K subscribers</p>
                    </div>
                  </div>

                  <button className="px-3 py-1 rounded-full bg-slate-900 text-white text-xs font-semibold">
                    Subscribe
                  </button>
                </div>

                {/* YT Description Box Preview */}
                <div className="bg-slate-50 rounded-lg p-2.5 text-[11px] text-slate-600 space-y-1 border border-slate-100">
                  <p className="font-semibold text-slate-700">Description Box Preview</p>
                  <p className="line-clamp-2">{description || 'No description provided'}</p>
                  {hashtags && <p className="text-blue-600 font-medium">{hashtags}</p>}
                </div>
              </div>
            </div>
          )}

          {/* ─── TIKTOK PREVIEW CARD ───────────────────────────────────────── */}
          {previewTab === 'TIKTOK' && (
            <div className="bg-neutral-950 rounded-2xl border border-neutral-800 shadow-xl overflow-hidden text-white relative max-w-sm mx-auto aspect-[9/16] flex flex-col justify-between p-4">
              {/* Background Video / Placeholder */}
              <div className="absolute inset-0 z-0 bg-neutral-900 flex items-center justify-center overflow-hidden">
                {activeMedia && isVideo ? (
                  <video src={activeMedia.url} controls className="w-full h-full object-cover" />
                ) : (
                  <div className="flex flex-col items-center justify-center text-neutral-500 text-xs px-4 text-center">
                    <div className="w-16 h-16 rounded-full bg-neutral-800 flex items-center justify-center mb-3">
                      <Play className="w-8 h-8 text-[#00f2fe] ml-1" />
                    </div>
                    <span className="font-semibold text-neutral-300">TikTok Video Preview (9:16)</span>
                    <span className="text-[11px] text-neutral-500 mt-1">Upload an MP4 video to preview playback</span>
                  </div>
                )}
                {/* Subtle dark gradient overlay on bottom for text readability */}
                <div className="absolute inset-x-0 bottom-0 h-48 bg-gradient-to-t from-black/80 via-black/40 to-transparent pointer-events-none" />
              </div>

              {/* TikTok Top Header */}
              <div className="relative z-10 flex items-center justify-between text-xs font-semibold px-2 pt-2 text-white/90 drop-shadow">
                <span>LIVE</span>
                <div className="flex items-center gap-3">
                  <span className="text-white/60">Following</span>
                  <span className="text-white border-b-2 border-white pb-0.5">For You</span>
                </div>
                <span>🔍</span>
              </div>

              {/* TikTok Right Action Sidebar */}
              <div className="absolute right-3 bottom-16 z-10 flex flex-col items-center gap-4 text-white">
                <div className="relative">
                  <img
                    src={activeTikTokAccount?.avatarUrl || 'https://via.placeholder.com/44'}
                    alt=""
                    className="w-10 h-10 rounded-full border-2 border-white object-cover"
                  />
                  <div className="absolute -bottom-1.5 left-1/2 -translate-x-1/2 w-4 h-4 rounded-full bg-[#fe2c55] text-white flex items-center justify-center text-[11px] font-bold">
                    +
                  </div>
                </div>

                <div className="flex flex-col items-center">
                  <button type="button" className="w-10 h-10 rounded-full bg-black/40 backdrop-blur-sm flex items-center justify-center text-white hover:text-[#fe2c55] transition-colors">
                    <ThumbsUp className="w-5 h-5" />
                  </button>
                  <span className="text-[10px] font-semibold mt-0.5">142.5K</span>
                </div>

                <div className="flex flex-col items-center">
                  <button type="button" className="w-10 h-10 rounded-full bg-black/40 backdrop-blur-sm flex items-center justify-center text-white">
                    <MessageCircle className="w-5 h-5" />
                  </button>
                  <span className="text-[10px] font-semibold mt-0.5">1,280</span>
                </div>

                <div className="flex flex-col items-center">
                  <button type="button" className="w-10 h-10 rounded-full bg-black/40 backdrop-blur-sm flex items-center justify-center text-white">
                    <Share className="w-5 h-5" />
                  </button>
                  <span className="text-[10px] font-semibold mt-0.5">Share</span>
                </div>

                <div className="w-9 h-9 rounded-full bg-neutral-800 border-2 border-neutral-600 flex items-center justify-center text-xs">
                  🎵
                </div>
              </div>

              {/* TikTok Bottom Left Metadata Overlay */}
              <div className="relative z-10 space-y-2 pr-16 pb-1">
                <h4 className="font-bold text-sm text-white drop-shadow">
                  @{activeTikTokAccount?.accountName ? activeTikTokAccount.accountName.replace(/^@/, '') : 'creator'}
                </h4>
                <p className="text-xs text-white/90 leading-snug line-clamp-3 drop-shadow">
                  {caption || title || 'Check out our new video!'}
                </p>
                {hashtags && (
                  <p className="text-xs font-semibold text-white drop-shadow">
                    {hashtags}
                  </p>
                )}
                <div className="flex items-center gap-2 text-[11px] text-white/80 pt-1">
                  <span>♪</span>
                  <span className="truncate">original sound - @{activeTikTokAccount?.accountName?.replace(/^@/, '') || 'creator'}</span>
                </div>
              </div>
            </div>
          )}
        </div>
      </div>

      {/* ─── STUDIO VIDEOS PICKER MODAL ────────────────────────────────────── */}
      {isStudioModalOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-sm animate-in fade-in duration-200">
          <div className="bg-white rounded-2xl border border-slate-200 shadow-2xl max-w-4xl w-full max-h-[85vh] flex flex-col overflow-hidden">
            <div className="px-6 py-4 border-b border-slate-100 flex items-center justify-between bg-slate-50/50">
              <div>
                <h3 className="font-bold text-base text-slate-900 flex items-center gap-2">
                  <Film className="w-5 h-5 text-indigo-600" />
                  Kho Video Đã Tạo Từ Studio (output/final)
                </h3>
                <p className="text-xs text-slate-500 mt-0.5">
                  Phân loại rõ ràng video Đã đăng và Chưa đăng để chọn nhanh không bị trùng lặp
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
                  <span>Đang tải danh sách video từ thư mục output/final...</span>
                </div>
              ) : !filteredStudioVideos || filteredStudioVideos.length === 0 ? (
                <div className="py-16 text-center text-slate-400">
                  <Film className="w-12 h-12 text-slate-300 mx-auto mb-2" />
                  <p className="font-medium text-slate-600 text-sm">
                    {studioFilterTab === 'UNPUBLISHED'
                      ? 'Tuyệt vời! Toàn bộ video trong máy đều đã được đăng.'
                      : studioFilterTab === 'PUBLISHED'
                      ? 'Chưa có video nào được ghi nhận đã đăng.'
                      : 'Chưa có video nào trong output/final.'}
                  </p>
                  <p className="text-xs mt-1">
                    {studioFilterTab === 'UNPUBLISHED'
                      ? 'Bạn có thể chuyển sang tab "Đã đăng" để kiểm tra hoặc tạo thêm video mới từ Studio.'
                      : 'Hãy render thêm video mới từ Studio (port 5000) hoặc chọn video để đăng.'}
                  </p>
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
                                Tạo: {new Date(item.createdAt).toLocaleString('vi-VN')}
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
                          onClick={() => handleSelectStudioVideo(item)}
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
                              <span>Đang nạp video...</span>
                            </>
                          ) : (
                            <>
                              <Check className="w-3.5 h-3.5" />
                              <span>
                                {item.isPublished
                                  ? 'Đăng lại video này'
                                  : 'Chọn video & Điền nội dung tự động'}
                              </span>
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

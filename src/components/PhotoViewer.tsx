import { useEffect, useCallback, useState, useRef } from 'react';
import { X, MapPin, Camera, Clock, Maximize2, Minimize2, Trash2, ChevronLeft, ChevronRight, Info, ZoomIn, ZoomOut, RotateCcw } from 'lucide-react';
import { cn } from '@/lib/utils';
import { useImageZoom } from '@/hooks/use-image-zoom';
import type { Photo } from '@/lib/mock-data';

interface PhotoViewerProps {
  photo: Photo;
  photos: Photo[];
  onClose: () => void;
  onNavigate: (photo: Photo) => void;
  onDelete?: (photo: Photo) => void;
}

function formatFileSize(bytes: number) {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function formatDateTime(dateStr: string) {
  const d = new Date(dateStr);
  return d.toLocaleDateString('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  });
}

const SWIPE_THRESHOLD = 50;
const SWIPE_DOWN_THRESHOLD = 100;
const CHROME_HIDE_MS = 2500;

type FullscreenDoc = Document & { webkitFullscreenElement?: Element | null; webkitExitFullscreen?: () => Promise<void> | void };
type FullscreenEl = HTMLElement & { webkitRequestFullscreen?: () => Promise<void> | void };

function fullscreenElement(): Element | null {
  const d = document as FullscreenDoc;
  return d.fullscreenElement ?? d.webkitFullscreenElement ?? null;
}

async function requestElementFullscreen(el: HTMLElement): Promise<boolean> {
  const e = el as FullscreenEl;
  try {
    if (e.requestFullscreen) { await e.requestFullscreen(); return true; }
    if (e.webkitRequestFullscreen) { await e.webkitRequestFullscreen(); return true; }
  } catch { /* not allowed (e.g. iPhone) — fall back to filling the window */ }
  return false;
}

async function exitDocumentFullscreen() {
  const d = document as FullscreenDoc;
  if (!fullscreenElement()) return;
  try {
    if (d.exitFullscreen) await d.exitFullscreen();
    else await d.webkitExitFullscreen?.();
  } catch { /* already left */ }
}

export default function PhotoViewer({ photo, photos, onClose, onNavigate, onDelete }: PhotoViewerProps) {
  const [loaded, setLoaded] = useState(false);
  const [showInfo, setShowInfo] = useState(false);
  const thumbStripRef = useRef<HTMLDivElement>(null);
  const rootRef = useRef<HTMLDivElement>(null);

  // Fullscreen covers the whole viewer (not just the <video>), so swiping, the arrows and
  // the keyboard keep working while moving between items. Where the browser can't make
  // an element fullscreen (iPhone), the viewer still switches to an edge-to-edge mode.
  const [fullscreen, setFullscreen] = useState(false);
  const [chromeVisible, setChromeVisible] = useState(true);
  const hideTimer = useRef<ReturnType<typeof setTimeout>>();

  const showChrome = useCallback(() => {
    setChromeVisible(true);
    if (hideTimer.current) clearTimeout(hideTimer.current);
    hideTimer.current = setTimeout(() => setChromeVisible(false), CHROME_HIDE_MS);
  }, []);

  const enterFullscreen = useCallback(async () => {
    setShowInfo(false);
    setFullscreen(true);
    showChrome();
    if (rootRef.current && fullscreenElement() !== rootRef.current) {
      await exitDocumentFullscreen(); // e.g. the video itself is fullscreen
      await requestElementFullscreen(rootRef.current);
    }
  }, [showChrome]);

  const exitFullscreen = useCallback(() => {
    setFullscreen(false);
    setChromeVisible(true);
    if (hideTimer.current) clearTimeout(hideTimer.current);
    exitDocumentFullscreen();
  }, []);

  const toggleFullscreen = useCallback(() => {
    if (fullscreen) exitFullscreen(); else enterFullscreen();
  }, [fullscreen, enterFullscreen, exitFullscreen]);

  useEffect(() => {
    const onChange = () => {
      const el = fullscreenElement();
      if (!el) {
        // Left browser fullscreen (Esc, system gesture): leave our mode too
        if (hideTimer.current) clearTimeout(hideTimer.current);
        setFullscreen(false);
        setChromeVisible(true);
      } else if (el.tagName === 'VIDEO' && rootRef.current) {
        // Try requesting fullscreen on the viewer directly so if the browser rejects it
        // (no user gesture), native video fullscreen remains active instead of exiting.
        requestElementFullscreen(rootRef.current).then((ok) => {
          if (ok) { setFullscreen(true); showChrome(); }
        });
      }
    };
    document.addEventListener('fullscreenchange', onChange);
    document.addEventListener('webkitfullscreenchange', onChange);
    return () => {
      document.removeEventListener('fullscreenchange', onChange);
      document.removeEventListener('webkitfullscreenchange', onChange);
    };
  }, [showChrome]);

  // Leaving the viewer always leaves fullscreen
  useEffect(() => {
    const root = rootRef.current;
    return () => {
      if (hideTimer.current) clearTimeout(hideTimer.current);
      if (root && fullscreenElement() === root) exitDocumentFullscreen();
    };
  }, []);

  const { containerRef, zoom, isZoomed, resetZoom, imageStyle, handlers: zoomHandlers } = useImageZoom();

  // Touch/swipe state (only when not zoomed)
  const touchStart = useRef<{ x: number; y: number } | null>(null);
  const [swipeOffset, setSwipeOffset] = useState(0);
  const [swipeY, setSwipeY] = useState(0);
  const swipeDirection = useRef<'horizontal' | 'vertical' | null>(null);

  const currentIndex = photos.findIndex((p) => p.id === photo.id);
  const hasPrev = currentIndex > 0;
  const hasNext = currentIndex < photos.length - 1;

  const goPrev = useCallback(() => {
    if (hasPrev) onNavigate(photos[currentIndex - 1]);
  }, [hasPrev, currentIndex, photos, onNavigate]);

  const goNext = useCallback(() => {
    if (hasNext) onNavigate(photos[currentIndex + 1]);
  }, [hasNext, currentIndex, photos, onNavigate]);

  useEffect(() => {
    setLoaded(false);
    setSwipeOffset(0);
    setSwipeY(0);
    swipeDirection.current = null;
    resetZoom();
  }, [photo.id, resetZoom]);

  // Scroll thumbnail strip to center current photo
  useEffect(() => {
    if (thumbStripRef.current) {
      const activeThumb = thumbStripRef.current.querySelector('[data-active="true"]');
      if (activeThumb) {
        activeThumb.scrollIntoView({ behavior: 'smooth', inline: 'center', block: 'nearest' });
      }
    }
  }, [currentIndex]);

  useEffect(() => {
    const handleKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === 'Escape') {
        if (isZoomed) { resetZoom(); } else if (fullscreen) { exitFullscreen(); } else { onClose(); }
        return;
      }
      if (e.key === 'f') {
        toggleFullscreen();
        return;
      }
      if (!isZoomed) {
        if (e.key === 'ArrowLeft') goPrev();
        if (e.key === 'ArrowRight') goNext();
      }
      if (e.key === 'i' && !fullscreen) setShowInfo((s) => !s);
      if (fullscreen) showChrome();
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [onClose, goPrev, goNext, isZoomed, resetZoom, fullscreen, exitFullscreen, toggleFullscreen, showChrome]);

  // Touch handlers for swipe — only when NOT zoomed
  const handleTouchStart = (e: React.TouchEvent) => {
    if (fullscreen) showChrome();
    if (isZoomed || e.touches.length > 1) return;
    touchStart.current = { x: e.touches[0].clientX, y: e.touches[0].clientY };
    swipeDirection.current = null;
  };

  const handleTouchMove = (e: React.TouchEvent) => {
    if (isZoomed || !touchStart.current || e.touches.length > 1) return;
    const dx = e.touches[0].clientX - touchStart.current.x;
    const dy = e.touches[0].clientY - touchStart.current.y;

    if (!swipeDirection.current) {
      if (Math.abs(dx) > 10 || Math.abs(dy) > 10) {
        swipeDirection.current = Math.abs(dy) > Math.abs(dx) ? 'vertical' : 'horizontal';
      }
      return;
    }

    if (swipeDirection.current === 'horizontal') {
      setSwipeOffset(dx);
    } else {
      setSwipeY(Math.max(0, dy));
    }
  };

  const handleTouchEnd = () => {
    if (isZoomed) return;
    if (swipeDirection.current === 'horizontal') {
      if (swipeOffset < -SWIPE_THRESHOLD && hasNext) goNext();
      else if (swipeOffset > SWIPE_THRESHOLD && hasPrev) goPrev();
    } else if (swipeDirection.current === 'vertical') {
      if (swipeY > SWIPE_DOWN_THRESHOLD) { if (fullscreen) exitFullscreen(); else onClose(); }
    }
    setSwipeOffset(0);
    setSwipeY(0);
    swipeDirection.current = null;
    touchStart.current = null;
  };

  const meta = photo.metadata;

  const THUMB_RANGE = 12;
  const thumbStart = Math.max(0, currentIndex - THUMB_RANGE);
  const thumbEnd = Math.min(photos.length, currentIndex + THUMB_RANGE + 1);
  const nearbyPhotos = photos.slice(thumbStart, thumbEnd);

  const dismissProgress = Math.min(swipeY / (SWIPE_DOWN_THRESHOLD * 2), 1);

  const zoomPercent = Math.round(zoom.scale * 100);

  return (
    <div
      ref={rootRef}
      className={cn(
        'fixed inset-0 z-50 flex flex-col fade-in',
        fullscreen ? 'bg-black' : 'bg-overlay/95 backdrop-blur-sm',
        fullscreen && !chromeVisible && 'cursor-none',
      )}
      style={{ opacity: 1 - dismissProgress * 0.5 }}
      onClick={isZoomed || fullscreen ? undefined : onClose}
      onMouseMove={fullscreen ? showChrome : undefined}
    >
      {/* Fullscreen overlay: exit + counter, fades out when idle */}
      {fullscreen && (
        <div
          className={cn(
            'absolute top-0 inset-x-0 z-20 flex items-center justify-between px-2 sm:px-4 pb-6 bg-gradient-to-b from-black/60 to-transparent transition-opacity duration-300',
            chromeVisible ? 'opacity-100' : 'opacity-0 pointer-events-none',
          )}
          style={{ paddingTop: 'max(0.5rem, env(safe-area-inset-top))' }}
          onClick={(e) => e.stopPropagation()}
        >
          <button
            onClick={exitFullscreen}
            className="p-2.5 rounded-full text-white/80 hover:text-white hover:bg-white/10 transition-colors active:scale-95"
            aria-label="Exit fullscreen"
          >
            <Minimize2 className="h-5 w-5" />
          </button>
          <span className="text-white/70 text-xs tabular-nums">{currentIndex + 1} / {photos.length}</span>
          <span className="w-10" />
        </div>
      )}

      {/* Top bar */}
      <div
        className={cn('shrink-0 flex items-center justify-between px-2 sm:px-4 z-10', fullscreen && 'hidden')}
        style={{ paddingTop: 'max(0.5rem, env(safe-area-inset-top))' }}
        onClick={(e) => e.stopPropagation()}
      >
        <button
          onClick={isZoomed ? resetZoom : onClose}
          className="p-2.5 rounded-full text-white/80 hover:text-white hover:bg-white/10 transition-colors active:scale-95"
          aria-label={isZoomed ? 'Reset zoom' : 'Close'}
        >
          <ChevronLeft className="h-5 w-5" />
        </button>

        {/* Center: counter or zoom level */}
        <span className="text-white/60 text-xs tabular-nums">
          {isZoomed ? `${zoomPercent}%` : `${currentIndex + 1} / ${photos.length}`}
        </span>

        <div className="flex items-center gap-0.5">
          {/* Zoom controls (desktop) */}
          {isZoomed && (
            <button
              onClick={resetZoom}
              className="hidden sm:flex p-2.5 rounded-full text-white/60 hover:text-white hover:bg-white/10 transition-colors active:scale-95"
              aria-label="Reset zoom"
            >
              <RotateCcw className="h-4 w-4" />
            </button>
          )}
          {onDelete && (
            <button
              onClick={() => onDelete(photo)}
              className="p-2.5 rounded-full text-white/60 hover:text-red-400 hover:bg-white/10 transition-colors active:scale-95"
              aria-label="Delete photo"
            >
              <Trash2 className="h-4.5 w-4.5" />
            </button>
          )}
          <button
            onClick={enterFullscreen}
            className="p-2.5 rounded-full text-white/60 hover:text-white hover:bg-white/10 transition-colors active:scale-95"
            aria-label="Fullscreen"
            title="Fullscreen (F)"
          >
            <Maximize2 className="h-4.5 w-4.5" />
          </button>
          <button
            onClick={() => setShowInfo(!showInfo)}
            className={cn(
              'p-2.5 rounded-full transition-colors active:scale-95',
              showInfo ? 'bg-white/20 text-white' : 'text-white/60 hover:text-white hover:bg-white/10',
            )}
            aria-label="Show info"
          >
            <Info className="h-4.5 w-4.5" />
          </button>
        </div>
      </div>

      {/* Main content area */}
      <div
        className="flex-1 flex min-h-0 relative"
        onClick={(e) => e.stopPropagation()}
        onTouchStart={(e) => { handleTouchStart(e); if (photo.type !== 'video') zoomHandlers.onTouchStart(e); }}
        onTouchMove={(e) => { handleTouchMove(e); if (photo.type !== 'video') zoomHandlers.onTouchMove(e); }}
        onTouchEnd={() => { handleTouchEnd(); if (photo.type !== 'video') zoomHandlers.onTouchEnd(); }}
      >
        {/* Desktop prev/next buttons — hidden when zoomed */}
        {hasPrev && !isZoomed && (
          <button
            onClick={goPrev}
            className={cn(
              'absolute left-2 sm:left-4 top-1/2 -translate-y-1/2 z-30 w-10 h-10 sm:w-12 sm:h-12 items-center justify-center rounded-full bg-black/40 text-white/80 hover:bg-black/60 hover:text-white transition-all active:scale-95',
              // In fullscreen: only for mouse/trackpad (touch swipes), and hidden when idle
              fullscreen ? 'hidden pointer-fine:flex' : 'hidden sm:flex',
              fullscreen && !chromeVisible && 'opacity-0 pointer-events-none',
            )}
            aria-label="Previous"
          >
            <ChevronLeft className="h-5 w-5" />
          </button>
        )}
        {hasNext && !isZoomed && (
          <button
            onClick={goNext}
            className={cn(
              'absolute right-2 sm:right-4 top-1/2 -translate-y-1/2 z-30 w-10 h-10 sm:w-12 sm:h-12 items-center justify-center rounded-full bg-black/40 text-white/80 hover:bg-black/60 hover:text-white transition-all active:scale-95',
              // In fullscreen: only for mouse/trackpad (touch swipes), and hidden when idle
              fullscreen ? 'hidden pointer-fine:flex' : 'hidden sm:flex',
              fullscreen && !chromeVisible && 'opacity-0 pointer-events-none',
            )}
            aria-label="Next"
          >
            <ChevronRight className="h-5 w-5" />
          </button>
        )}

        {/* Image or Video */}
        <div
          ref={containerRef}
          className={cn(
            'flex-1 flex items-center justify-center transition-all duration-300 overflow-hidden',
            fullscreen ? 'p-0' : 'p-2 sm:p-12',
            showInfo && 'lg:mr-72',
          )}
          style={{
            transform: !isZoomed && swipeDirection.current === 'horizontal' && swipeOffset
              ? `translateX(${swipeOffset * 0.4}px)`
              : !isZoomed && swipeDirection.current === 'vertical' && swipeY
              ? `translateY(${swipeY * 0.6}px) scale(${1 - dismissProgress * 0.1})`
              : undefined,
            transition: (swipeOffset || swipeY) ? 'none' : 'transform 0.3s ease',
          }}
          onWheel={photo.type !== 'video' ? zoomHandlers.onWheel : undefined}
          onDoubleClick={photo.type !== 'video' ? zoomHandlers.onDoubleClick : undefined}
          onMouseDown={photo.type !== 'video' ? zoomHandlers.onMouseDown : undefined}
          onMouseMove={photo.type !== 'video' ? zoomHandlers.onMouseMove : undefined}
          onMouseUp={photo.type !== 'video' ? zoomHandlers.onMouseUp : undefined}
          onMouseLeave={photo.type !== 'video' ? zoomHandlers.onMouseLeave : undefined}
        >
          {photo.type === 'video' ? (
            <video
              key={photo.id}
              src={photo.fullUrl}
              controls
              // Our fullscreen button replaces the browser's, so navigation keeps working
              controlsList="nofullscreen"
              autoPlay
              loop
              playsInline
              onDoubleClick={toggleFullscreen}
              x-webkit-airplay="allow"
              onLoadedData={() => setLoaded(true)}
              className={cn(
                'max-w-full max-h-full transition-all duration-500',
                fullscreen ? 'w-full h-full object-contain' : 'rounded-sm',
                loaded ? 'opacity-100 scale-100' : 'opacity-0 scale-[0.97]',
              )}
            />
          ) : (
            <img
              src={photo.fullUrl}
              alt={photo.filename}
              onLoad={() => setLoaded(true)}
              className={cn(
                'max-w-full max-h-full object-contain select-none',
                fullscreen ? 'w-full h-full' : 'rounded-sm',
                loaded ? 'opacity-100' : 'opacity-0',
              )}
              style={imageStyle}
              draggable={false}
            />
          )}
          {!loaded && (
            <div className="absolute w-12 h-12 rounded-full border-2 border-white/20 border-t-white/80 animate-spin" />
          )}
        </div>

        {/* Info panel (desktop) */}
        {showInfo && (
          <div
            className="hidden lg:block absolute right-0 top-0 bottom-0 w-72 bg-card border-l border-border overflow-y-auto p-5 fade-in"
            onClick={(e) => e.stopPropagation()}
          >
            <h3 className="font-semibold text-foreground mb-4">Details</h3>
            <div className="space-y-4 text-sm">
              <div>
                <p className="text-muted-foreground text-xs uppercase tracking-wider mb-1">File</p>
                <p className="text-foreground font-medium">{photo.filename}</p>
                <p className="text-muted-foreground text-xs">{photo.width} × {photo.height} · {formatFileSize(photo.fileSize)}</p>
              </div>

              {meta.dateTaken && (
                <div className="flex items-start gap-2.5">
                  <Clock className="h-4 w-4 text-muted-foreground mt-0.5 shrink-0" />
                  <div>
                    <p className="text-xs text-muted-foreground uppercase tracking-wider mb-0.5">Date</p>
                    <p className="text-foreground">{formatDateTime(meta.dateTaken)}</p>
                  </div>
                </div>
              )}

              {meta.location && (
                <div className="flex items-start gap-2.5">
                  <MapPin className="h-4 w-4 text-muted-foreground mt-0.5 shrink-0" />
                  <div>
                    <p className="text-xs text-muted-foreground uppercase tracking-wider mb-0.5">Location</p>
                    <p className="text-foreground">{meta.location}</p>
                  </div>
                </div>
              )}

              {meta.camera && (
                <div className="flex items-start gap-2.5">
                  <Camera className="h-4 w-4 text-muted-foreground mt-0.5 shrink-0" />
                  <div>
                    <p className="text-xs text-muted-foreground uppercase tracking-wider mb-0.5">Camera</p>
                    <p className="text-foreground">{meta.camera}</p>
                  </div>
                </div>
              )}

              {(meta.aperture || meta.shutterSpeed || meta.iso) && (
                <div>
                  <p className="text-xs text-muted-foreground uppercase tracking-wider mb-2">Exposure</p>
                  <div className="grid grid-cols-3 gap-2">
                    {meta.aperture && (
                      <div className="bg-muted rounded-md p-2 text-center">
                        <p className="text-xs text-muted-foreground">Aperture</p>
                        <p className="text-foreground font-mono text-sm">{meta.aperture}</p>
                      </div>
                    )}
                    {meta.shutterSpeed && (
                      <div className="bg-muted rounded-md p-2 text-center">
                        <p className="text-xs text-muted-foreground">Shutter</p>
                        <p className="text-foreground font-mono text-sm">{meta.shutterSpeed}</p>
                      </div>
                    )}
                    {meta.iso && (
                      <div className="bg-muted rounded-md p-2 text-center">
                        <p className="text-xs text-muted-foreground">ISO</p>
                        <p className="text-foreground font-mono text-sm">{meta.iso}</p>
                      </div>
                    )}
                  </div>
                </div>
              )}

              <div className="pt-2 border-t border-border">
                <p className="text-xs text-muted-foreground uppercase tracking-wider mb-1">Path</p>
                <p className="text-foreground font-mono text-xs break-all">{photo.path}</p>
              </div>
            </div>
          </div>
        )}

        {/* Mobile info sheet */}
        {showInfo && (
          <div
            className="lg:hidden absolute inset-x-0 bottom-0 z-20 bg-card/95 backdrop-blur-md border-t border-border rounded-t-2xl max-h-[50vh] overflow-y-auto p-4 fade-in-up"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="w-10 h-1 rounded-full bg-muted-foreground/30 mx-auto mb-3" />
            <div className="space-y-3 text-sm">
              <div>
                <p className="text-foreground font-medium truncate">{photo.filename}</p>
                <p className="text-muted-foreground text-xs">{photo.width} × {photo.height} · {formatFileSize(photo.fileSize)}</p>
              </div>
              {meta.dateTaken && (
                <div className="flex items-center gap-2">
                  <Clock className="h-4 w-4 text-muted-foreground shrink-0" />
                  <span className="text-foreground text-xs">{formatDateTime(meta.dateTaken)}</span>
                </div>
              )}
              {meta.location && (
                <div className="flex items-center gap-2">
                  <MapPin className="h-4 w-4 text-muted-foreground shrink-0" />
                  <span className="text-foreground text-xs">{meta.location}</span>
                </div>
              )}
              {meta.camera && (
                <div className="flex items-center gap-2">
                  <Camera className="h-4 w-4 text-muted-foreground shrink-0" />
                  <span className="text-foreground text-xs">{meta.camera}</span>
                </div>
              )}
              {(meta.aperture || meta.shutterSpeed || meta.iso) && (
                <div className="flex gap-2">
                  {meta.aperture && <span className="bg-muted rounded px-2 py-1 text-xs text-foreground">{meta.aperture}</span>}
                  {meta.shutterSpeed && <span className="bg-muted rounded px-2 py-1 text-xs text-foreground">{meta.shutterSpeed}</span>}
                  {meta.iso && <span className="bg-muted rounded px-2 py-1 text-xs text-foreground">ISO {meta.iso}</span>}
                </div>
              )}
              <p className="text-muted-foreground font-mono text-[10px] break-all pt-1 border-t border-border">{photo.path}</p>
            </div>
          </div>
        )}
      </div>

      {/* Thumbnail strip at bottom */}
      <div
        className={cn('shrink-0 bg-overlay/80 backdrop-blur-sm border-t border-white/10 py-1.5 sm:py-2 px-1 sm:px-2', fullscreen && 'hidden')}
        onClick={(e) => e.stopPropagation()}
      >
        <div
          ref={thumbStripRef}
          className="flex gap-1.5 overflow-x-auto scrollbar-thin justify-center"
          style={{ scrollbarWidth: 'none' }}
        >
          {nearbyPhotos.map((p, i) => {
            const realIndex = thumbStart + i;
            const isActive = realIndex === currentIndex;
            return (
              <button
                key={p.id}
                data-active={isActive}
                onClick={() => onNavigate(p)}
                className={cn(
                  'shrink-0 rounded-md overflow-hidden transition-all duration-200',
                  isActive
                    ? 'ring-2 ring-primary w-14 h-14 sm:w-16 sm:h-16 opacity-100'
                    : 'w-10 h-10 sm:w-12 sm:h-12 opacity-50 hover:opacity-80',
                )}
              >
                <img
                  src={p.thumbnailUrl || p.fullUrl}
                  alt={p.filename}
                  className="w-full h-full object-cover"
                  loading="lazy"
                  draggable={false}
                />
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}

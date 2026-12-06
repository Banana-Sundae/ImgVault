import { useState, useMemo, useEffect, useCallback, useRef } from 'react';
import { cn } from '@/lib/utils';
import AppHeader, { type ViewMode } from '@/components/AppHeader';
import SortControl, { type SortField, type SortOrder } from '@/components/SortControl';
import BottomNav from '@/components/BottomNav';
import FolderSidebar from '@/components/FolderSidebar';
import SearchBar from '@/components/SearchBar';
import PhotoGrid from '@/components/PhotoGrid';
import PhotoMap from '@/components/PhotoMap';
import StatsDashboard from '@/components/StatsDashboard';

import CleanupView from '@/components/CleanupView';
import TrashView from '@/components/TrashView';
import AlbumsView from '@/components/AlbumsView';
import RecentView from '@/components/RecentView';
import SettingsView from '@/components/SettingsView';
import PhotoViewer from '@/components/PhotoViewer';
import UploadDialog from '@/components/UploadDialog';
import { type Photo, type Folder } from '@/lib/mock-data';
import { fetchPhotos, fetchFolders, fetchMapPhotos, fetchStats, deletePhotos, isApiAvailable } from '@/lib/api-client';
import { toast } from 'sonner';

const PAGE_SIZE = 500;

export default function Index() {
  // Initialize theme on mount
  useEffect(() => {
    const saved = localStorage.getItem('imgvault-theme');
    if (saved === 'light') {
      document.documentElement.classList.remove('dark');
    } else {
      document.documentElement.classList.add('dark');
    }
  }, []);
  const [selectedFolder, setSelectedFolder] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState('');
  const [typeFilter, setTypeFilter] = useState<string | null>(null);

  // Sorting — remembered per browser (wrapped in try/catch: storage can be unavailable)
  const [sortField, setSortField] = useState<SortField>(() => {
    try {
      const v = localStorage.getItem('imgvault-sort');
      return v && ['date', 'modified', 'name', 'size', 'duration', 'random'].includes(v) ? (v as SortField) : 'date';
    } catch { return 'date'; }
  });
  const [sortOrder, setSortOrder] = useState<SortOrder>(() => {
    try { return localStorage.getItem('imgvault-sort-order') === 'asc' ? 'asc' : 'desc'; } catch { return 'desc'; }
  });
  const [randomSeed, setRandomSeed] = useState(() => Math.random().toString(36).slice(2, 10));
  useEffect(() => {
    try {
      localStorage.setItem('imgvault-sort', sortField);
      localStorage.setItem('imgvault-sort-order', sortOrder);
    } catch { /* ignore */ }
  }, [sortField, sortOrder]);
  // Video length only makes sense in the Videos view
  const effectiveSort: SortField = sortField === 'duration' && typeFilter !== 'video' ? 'date' : sortField;
  const [selectedPhoto, setSelectedPhoto] = useState<Photo | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [viewMode, setViewMode] = useState<ViewMode>('grid');

  const [photos, setPhotos] = useState<Photo[]>([]);
  const [mapPhotos, setMapPhotos] = useState<Photo[]>([]);
  const [totalCount, setTotalCount] = useState(0);
  const [folders, setFolders] = useState<Folder[]>([]);
  const [stats, setStats] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [deleteMode, setDeleteMode] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [uploadOpen, setUploadOpen] = useState(false);
  const [uploadBusy, setUploadBusy] = useState(false);

  // Debounce search query
  const [debouncedQuery, setDebouncedQuery] = useState('');
  const debounceRef = useRef<ReturnType<typeof setTimeout>>();

  useEffect(() => {
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => setDebouncedQuery(searchQuery), 300);
    return () => { if (debounceRef.current) clearTimeout(debounceRef.current); };
  }, [searchQuery]);

  // Build API params from current filters
  const apiParams = useMemo(() => ({
    folder: selectedFolder || undefined,
    query: debouncedQuery || undefined,
    type: typeFilter || undefined,
    sort: effectiveSort,
    order: sortOrder,
    seed: effectiveSort === 'random' ? randomSeed : undefined,
  }), [selectedFolder, debouncedQuery, typeFilter, effectiveSort, sortOrder, randomSeed]);

  // Track active loadPhotos request so stale responses don't overwrite newer filters
  const loadGenRef = useRef(0);

  // Load first page when filters change; pass silent=true for background refreshes
  const loadPhotos = useCallback(async (opts?: { silent?: boolean }) => {
    const gen = ++loadGenRef.current;
    if (!opts?.silent) setLoading(true);
    try {
      const result = await fetchPhotos({ ...apiParams, limit: PAGE_SIZE, offset: 0 });
      if (gen !== loadGenRef.current) return;
      setPhotos(result.items);
      setTotalCount(result.total);
    } catch (e) {
      if (gen === loadGenRef.current) {
        console.error('Failed to load photos:', e);
      }
    } finally {
      if (!opts?.silent && gen === loadGenRef.current) setLoading(false);
    }
  }, [apiParams]);

  // Load map photos only when Map view is active (decoupled from sort/order/type)
  const mapGenRef = useRef(0);
  const loadMapPhotos = useCallback(async () => {
    const gen = ++mapGenRef.current;
    try {
      const mapResult = await fetchMapPhotos({
        folder: selectedFolder || undefined,
        query: debouncedQuery || undefined,
        limit: 20000,
      });
      if (gen !== mapGenRef.current) return;
      setMapPhotos(mapResult.items);
    } catch (e) {
      if (gen === mapGenRef.current) {
        console.error('Failed to load map photos:', e);
      }
    }
  }, [selectedFolder, debouncedQuery]);

  useEffect(() => {
    if (viewMode === 'map') {
      loadMapPhotos();
    }
  }, [viewMode, loadMapPhotos]);

  // Clear selection when filter or view changes so hidden items aren't accidentally deleted
  useEffect(() => {
    setSelectedIds(new Set());
  }, [selectedFolder, debouncedQuery, typeFilter, viewMode]);

  // Load next page (infinite scroll)
  const loadMore = useCallback(async () => {
    if (loadingMore || photos.length >= totalCount) return;
    const gen = loadGenRef.current;
    setLoadingMore(true);
    try {
      const result = await fetchPhotos({ ...apiParams, limit: PAGE_SIZE, offset: photos.length });
      if (gen !== loadGenRef.current) return;
      setPhotos(prev => {
        const seen = new Set(prev.map(p => p.id));
        const next = result.items.filter(p => !seen.has(p.id));
        return next.length > 0 ? [...prev, ...next] : prev;
      });
    } catch (e) {
      console.error('Failed to load more photos:', e);
    } finally {
      setLoadingMore(false);
    }
  }, [apiParams, photos.length, totalCount, loadingMore]);

  // Initial load
  useEffect(() => {
    const init = async () => {
      const apiReady = await isApiAvailable(true);
      const [, foldersResult] = await Promise.all([
        loadPhotos(),
        fetchFolders(),
      ]);
      setFolders(foldersResult);

      if (!apiReady) {
        window.setTimeout(() => {
          isApiAvailable(true).then((ready) => {
            if (ready) loadPhotos();
          });
        }, 3000);
      }
    };
    init();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Reload photos when filters change (not on first mount)
  const isFirstMount = useRef(true);
  useEffect(() => {
    if (isFirstMount.current) {
      isFirstMount.current = false;
      return;
    }
    loadPhotos();
  }, [loadPhotos]);

  // New media landed (upload or download): silently refresh so scroll/view isn't destroyed
  const refreshAfterUpload = useCallback(() => {
    loadPhotos({ silent: true });
    if (viewMode === 'map') loadMapPhotos();
    fetchFolders().then(setFolders).catch(console.error);
    setStats(null);
  }, [loadPhotos, loadMapPhotos, viewMode]);

  // Load stats from server when switching to stats view
  const [statsError, setStatsError] = useState(false);
  useEffect(() => {
    if (viewMode === 'stats' && !stats && !statsError) {
      fetchStats()
        .then(setStats)
        .catch((e) => {
          console.error(e);
          setStatsError(true);
        });
    }
  }, [viewMode, stats, statsError]);

  // Select All: make sure every matching item is loaded (not just the pages
  // scrolled so far), then select them all. Clicking again clears the selection.
  const [selectAllBusy, setSelectAllBusy] = useState(false);
  const handleSelectAll = async () => {
    const targetCap = Math.min(totalCount, 50000);
    if (selectedIds.size > 0 && selectedIds.size >= targetCap) {
      setSelectedIds(new Set());
      return;
    }
    const gen = loadGenRef.current;
    setSelectAllBusy(true);
    try {
      let all = photos;
      if (photos.length < targetCap) {
        const result = await fetchPhotos({ ...apiParams, limit: targetCap - photos.length, offset: photos.length });
        if (gen !== loadGenRef.current) return;
        const seen = new Set(photos.map(p => p.id));
        all = [...photos, ...result.items.filter(p => !seen.has(p.id))];
        setPhotos(all);
      }
      if (gen !== loadGenRef.current) return;
      setSelectedIds(new Set(all.map(p => p.id)));
    } catch (e) {
      console.error('Failed to load all photos for select all:', e);
      toast.error('Could not load everything to select');
    } finally {
      setSelectAllBusy(false);
    }
  };

  const handleToggleGroup = useCallback((ids: string[], select: boolean) => {
    setSelectedIds(prev => {
      const next = new Set(prev);
      for (const id of ids) {
        if (select) next.add(id);
        else next.delete(id);
      }
      return next;
    });
  }, []);

  const handleDeleteSelected = async () => {
    if (selectedIds.size === 0) return;
    if (!confirm(`Delete ${selectedIds.size} file(s)? They will be moved to trash.`)) return;
    try {
      await deletePhotos(Array.from(selectedIds));
      setPhotos(prev => prev.filter(p => !selectedIds.has(p.id)));
      setMapPhotos(prev => prev.filter(p => !selectedIds.has(p.id)));
      setTotalCount(prev => Math.max(0, prev - selectedIds.size));
      toast.success(`${selectedIds.size} file(s) moved to trash`);
      setSelectedIds(new Set());
    } catch {
      toast.error('Failed to delete files');
    }
  };

  const handleDeleteSingle = async (photo: Photo) => {
    if (!confirm(`Delete "${photo.filename}"? It will be moved to trash.`)) return;
    try {
      await deletePhotos([photo.id]);
      setPhotos(prev => prev.filter(p => p.id !== photo.id));
      setMapPhotos(prev => prev.filter(p => p.id !== photo.id));
      setTotalCount(prev => prev - 1);
      toast.success('Moved to trash');
      const idx = photos.findIndex(p => p.id === photo.id);
      const remaining = photos.filter(p => p.id !== photo.id);
      if (remaining.length === 0) {
        setSelectedPhoto(null);
      } else {
        setSelectedPhoto(remaining[Math.min(idx, remaining.length - 1)]);
      }
    } catch {
      toast.error('Failed to delete file');
    }
  };

  return (
    <div className="app-shell flex flex-col bg-background overflow-hidden">
      <AppHeader
        onToggleSidebar={() => setSidebarOpen(true)}
        viewMode={viewMode}
        onViewModeChange={setViewMode}
        typeFilter={typeFilter}
        onTypeFilterChange={setTypeFilter}
        deleteMode={deleteMode}
        onDeleteModeChange={(on) => {
          setDeleteMode(on);
          if (!on) setSelectedIds(new Set());
        }}
        selectedCount={selectedIds.size}
        selectedIds={selectedIds}
        onDeleteSelected={handleDeleteSelected}
        totalCount={totalCount}
        onSelectAll={handleSelectAll}
        selectAllBusy={selectAllBusy}
        onReindexComplete={loadPhotos}
        onAddToAlbumComplete={() => {
          setDeleteMode(false);
          setSelectedIds(new Set());
        }}
        onUpload={() => setUploadOpen(true)}
        uploadBusy={uploadBusy}
      />
      <div className="flex flex-1 min-h-0">
        <FolderSidebar
          folders={folders}
          selectedFolder={selectedFolder}
          onSelectFolder={setSelectedFolder}
          open={sidebarOpen}
          onClose={() => setSidebarOpen(false)}
        />
        <main className="flex-1 flex flex-col min-w-0 overflow-hidden lg:pb-0">
          {(viewMode === 'grid' || viewMode === 'map') && (
            <div className="px-3 sm:px-5 pt-3 sm:pt-4 pb-2 flex items-center gap-2">
              <div className="flex-1 min-w-0">
                <SearchBar
                  value={searchQuery}
                  onChange={setSearchQuery}
                  resultCount={totalCount}
                />
              </div>
              {viewMode === 'grid' && (
                <SortControl
                  sort={effectiveSort}
                  order={sortOrder}
                  videosOnly={typeFilter === 'video'}
                  onSortChange={(s) => {
                    if (s === 'random') setRandomSeed(Math.random().toString(36).slice(2, 10));
                    setSortField(s);
                  }}
                  onOrderChange={setSortOrder}
                  onReshuffle={() => setRandomSeed(Math.random().toString(36).slice(2, 10))}
                />
              )}
            </div>
          )}
          <div className={cn(
            "flex-1 min-h-0 px-3 sm:px-5",
            viewMode !== 'grid' && "overflow-y-auto scrollbar-thin pb-6",
            (viewMode === 'trash' || viewMode === 'cleanup' || viewMode === 'settings') && "overflow-hidden"
          )}>
            {loading && (viewMode === 'grid' || viewMode === 'map') ? (
              <div className="flex items-center justify-center h-full">
                <div className="text-center fade-in">
                  <div className="w-8 h-8 rounded-full border-2 border-muted-foreground/20 border-t-primary animate-spin mx-auto mb-3" />
                  <p className="text-sm text-muted-foreground">Loading library...</p>
                </div>
              </div>
            ) : viewMode === 'grid' ? (
              <PhotoGrid
                photos={photos}
                groupByDate={effectiveSort === 'date'}
                onSelect={deleteMode ? undefined : setSelectedPhoto}
                hasMore={photos.length < totalCount}
                loadingMore={loadingMore}
                onLoadMore={loadMore}
                deleteMode={deleteMode}
                selectedIds={selectedIds}
                onToggleGroup={handleToggleGroup}
                onToggleSelect={(id) => {
                  setSelectedIds(prev => {
                    const next = new Set(prev);
                    if (next.has(id)) next.delete(id);
                    else next.add(id);
                    return next;
                  });
                }}
              />
            ) : viewMode === 'map' ? (
              <PhotoMap photos={mapPhotos} onSelect={setSelectedPhoto} folder={selectedFolder} query={debouncedQuery} />
            ) : viewMode === 'cleanup' ? (
              <CleanupView onSelect={setSelectedPhoto} />
            ) : viewMode === 'trash' ? (
              <TrashView />
            ) : viewMode === 'albums' ? (
              <AlbumsView onSelectPhoto={setSelectedPhoto} />
            ) : viewMode === 'recent' ? (
              <RecentView onSelectPhoto={setSelectedPhoto} />
            ) : viewMode === 'settings' ? (
              <SettingsView onSelectPhoto={setSelectedPhoto} />
            ) : (
              <StatsDashboard
                stats={stats}
                error={statsError}
                onRetry={() => {
                  setStatsError(false);
                  fetchStats().then(setStats).catch(() => setStatsError(true));
                }}
              />
            )}
          </div>
        </main>
      </div>

      {/* Mobile bottom navigation */}
      <BottomNav viewMode={viewMode} onViewModeChange={setViewMode} />

      <UploadDialog
        open={uploadOpen}
        onOpenChange={setUploadOpen}
        currentFolder={selectedFolder}
        onUploaded={refreshAfterUpload}
        onBusyChange={setUploadBusy}
      />

      {selectedPhoto && (
        <PhotoViewer
          photo={selectedPhoto}
          photos={photos}
          onClose={() => setSelectedPhoto(null)}
          onNavigate={setSelectedPhoto}
          onDelete={handleDeleteSingle}
        />
      )}
    </div>
  );
}

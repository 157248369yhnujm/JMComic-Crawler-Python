import React, { useCallback, useEffect, useRef, useState } from 'react';
import ReactDOM from 'react-dom/client';

import '@fontsource-variable/newsreader';
import '@fontsource-variable/plus-jakarta-sans';
import '@fontsource-variable/jetbrains-mono';

import './styles/tokens.css';
import './styles/base.css';
import './styles/shell.css';
import './styles/folio-card.css';
import './styles/pages.css';
import './styles/reader.css';

import { api } from './api/client';
import { CommandPalette } from './components/CommandPalette';
import { Masthead } from './components/Masthead';
import { TagStudioModal } from './components/TagStudioModal';
import { ToastHost } from './components/ToastHost';
import { TransferDrawer } from './components/TransferDrawer';
import { AlbumDetailPage } from './pages/AlbumDetailPage';
import { DownloadsPage } from './pages/DownloadsPage';
import { FavoritesPage } from './pages/FavoritesPage';
import { HomePage } from './pages/HomePage';
import { LocalDetailPage } from './pages/LocalDetailPage';
import { LocalShelfPage } from './pages/LocalShelfPage';
import { RankingPage } from './pages/RankingPage';
import { SearchPage } from './pages/SearchPage';
import { SettingsPage } from './pages/SettingsPage';
import { ReaderView } from './reader/ReaderView';
import { checkAuthStatus } from './stores/authStore';
import { loadLocalLibrary } from './stores/libraryStore';
import { useRoute } from './stores/routerStore';
import { setDedupSimilar } from './stores/selectionStore';
import { startTransferMonitor, useTransfers } from './stores/transferStore';

const App: React.FC = () => {
  const route = useRoute();
  const transfers = useTransfers();

  const [commandOpen, setCommandOpen] = useState(false);
  const [tagStudioOpen, setTagStudioOpen] = useState(false);
  const tagRenameCbRef = useRef<((oldName: string, newName: string) => void) | undefined>(
    undefined
  );

  useEffect(() => {
    void checkAuthStatus();
    void loadLocalLibrary({ force: false });
    startTransferMonitor();
    api
      .getSettings()
      .then((s) => {
        if (typeof s.dedup_similar === 'boolean') {
          setDedupSimilar(s.dedup_similar);
        }
      })
      .catch(() => {});
  }, []);

  // Global keyboard shortcuts: Cmd/Ctrl+K or `/` opens Command Palette / focuses search
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (route.page === 'reader') return;

      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setCommandOpen((v) => !v);
        return;
      }

      const target = e.target as HTMLElement | null;
      const inInput =
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'SELECT' ||
          target.tagName === 'TEXTAREA' ||
          target.isContentEditable);

      if (!inInput && !e.metaKey && !e.ctrlKey && !e.altKey && e.key === '/') {
        e.preventDefault();
        if (route.page === 'local') {
          document.getElementById('local-search-input')?.focus();
        } else if (route.page === 'search') {
          document.getElementById('search-q')?.focus();
        } else {
          setCommandOpen(true);
        }
      }
    };

    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [route.page]);

  const handleOpenTagStudio = useCallback(
    (onRenamed?: (oldName: string, newName: string) => void) => {
      tagRenameCbRef.current = onRenamed;
      setTagStudioOpen(true);
    },
    []
  );

  // Full-bleed Reader takeover inside SPA
  if (route.page === 'reader') {
    return (
      <main id="main-content" className="reader-host-surface">
        <ReaderView query={route.query} standalone={false} />
      </main>
    );
  }

  return (
    <>
      <a className="skip-link" href="#main-content" onClick={(event) => {
        event.preventDefault();
        document.getElementById('main-content')?.focus();
      }}>
        跳转到主要内容
      </a>

      <div id="app" className="folio-shell" inert={transfers.drawerOpen ? true : undefined}>
        <Masthead onOpenCommandPalette={() => setCommandOpen(true)} />

        <main id="main-content" className="folio-main-stage" tabIndex={-1}>
          {route.page === 'home' && <HomePage />}
          {route.page === 'local' && <LocalShelfPage onOpenTagStudio={handleOpenTagStudio} />}
          {route.page === 'local-detail' && <LocalDetailPage key={route.param} />}
          {route.page === 'search' && <SearchPage />}
          {route.page === 'ranking' && <RankingPage />}
          {route.page === 'album' && <AlbumDetailPage key={route.param} />}
          {route.page === 'favorites' && <FavoritesPage />}
          {route.page === 'downloads' && <DownloadsPage />}
          {route.page === 'settings' && <SettingsPage />}
        </main>
      </div>

      <TransferDrawer />

      <CommandPalette
        open={commandOpen}
        onClose={() => setCommandOpen(false)}
        onOpenTagStudio={() => handleOpenTagStudio()}
      />

      <TagStudioModal
        open={tagStudioOpen}
        onClose={() => setTagStudioOpen(false)}
        onTagRenamedOrMerged={(oldName, newName) => tagRenameCbRef.current?.(oldName, newName)}
      />

      <ToastHost />
    </>
  );
};

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);

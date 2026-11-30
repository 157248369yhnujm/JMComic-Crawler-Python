import React, { useEffect, useRef, useState } from 'react';
import {
  Bookmark,
  Compass,
  Download,
  Flame,
  LayoutGrid,
  Library,
  Menu,
  Search,
  Settings,
  SunMoon,
  User,
  X,
} from 'lucide-react';
import { useAuth } from '../stores/authStore';
import { useLibrary } from '../stores/libraryStore';
import { navigate, type PageName, useRoute } from '../stores/routerStore';
import { setThemeMode, useTheme } from '../stores/themeStore';
import { setTransferDrawerOpen, useTransfers } from '../stores/transferStore';
import type { ThemeMode } from '../types/models';
import { formatNumber } from '../utils/format';

export interface MastheadProps {
  onOpenCommandPalette: () => void;
}

const NAV_ITEMS: Array<{
  page: PageName;
  href: string;
  label: string;
  en: string;
  icon: React.FC<{ size?: number }>;
}> = [
  { page: 'home', href: '#home', label: '阅览室', en: 'ATELIER', icon: LayoutGrid },
  { page: 'local', href: '#local', label: '本地书架', en: 'ARCHIVE', icon: Library },
  { page: 'search', href: '#search', label: '探索作品', en: 'EXPLORE', icon: Compass },
  { page: 'ranking', href: '#ranking', label: '排行榜', en: 'CHARTS', icon: Flame },
  { page: 'favorites', href: '#favorites', label: '我的收藏', en: 'VAULT', icon: Bookmark },
  { page: 'downloads', href: '#downloads', label: '下载队列', en: 'QUEUE', icon: Download },
];

export const Masthead: React.FC<MastheadProps> = ({ onOpenCommandPalette }) => {
  const route = useRoute();
  const theme = useTheme();
  const transfers = useTransfers();
  const library = useLibrary();
  const auth = useAuth();

  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const hamburgerRef = useRef<HTMLButtonElement | null>(null);
  const dlTriggerRef = useRef<HTMLButtonElement | null>(null);

  // Close mobile drawer when route changes
  useEffect(() => {
    setMobileMenuOpen(false);
  }, [route.rawHash]);

  // Escape closes mobile menu
  useEffect(() => {
    if (!mobileMenuOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        setMobileMenuOpen(false);
        hamburgerRef.current?.focus();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [mobileMenuOpen]);

  const activeRootPage: PageName =
    route.page === 'local-detail'
      ? 'local'
      : route.page === 'album'
        ? 'search'
        : route.page;

  const autoThemeLabel = `跟随浏览器（${theme.browserScheme === 'dark' ? '深色' : '浅色'}）`;

  return (
    <>
      <header id="navbar" className="folio-masthead" aria-label="主导航">
        <div className="folio-masthead-inner">
          {/* Left: Mobile Hamburger + Brand Seal */}
          <div className="masthead-brand-cluster">
            <button
              ref={hamburgerRef}
              type="button"
              id="nav-hamburger"
              className="masthead-icon-btn mobile-nav-btn"
              aria-label="打开导航"
              aria-expanded={mobileMenuOpen}
              aria-controls="nav-links"
              onClick={() => setMobileMenuOpen((v) => !v)}
            >
              <Menu size={19} />
            </button>

            <a
              href="#home"
              className="folio-brand-seal"
              onClick={(e) => {
                e.preventDefault();
                navigate('#home');
              }}
            >
              <span className="folio-seal-glyph" aria-hidden="true">
                <i />
                <i />
                <i />
                <em />
              </span>
              <span className="folio-brand-wordmark">
                <strong>帙 · FOLIO</strong>
                <small>MONOGRAPH ARCHIVE</small>
              </span>
            </a>
          </div>

          {/* Center: Architectural Primary Navigation */}
          <nav
            id="nav-links"
            className={`masthead-nav-rail ${mobileMenuOpen ? 'is-open' : ''}`}
            aria-label="站点分区"
          >
            <div className="mobile-drawer-head">
              <span className="folio-brand-wordmark">
                <strong>帙 · 私人漫画馆</strong>
                <small>FOLIO ARCHIVE</small>
              </span>
              <button
                type="button"
                id="nav-close"
                className="masthead-icon-btn"
                aria-label="关闭导航"
                onClick={() => setMobileMenuOpen(false)}
              >
                <X size={18} />
              </button>
            </div>

            <div className="masthead-nav-items">
              {NAV_ITEMS.map((item) => {
                const Icon = item.icon;
                const isActive = activeRootPage === item.page;
                return (
                  <a
                    key={item.page}
                    href={item.href}
                    data-page={item.page}
                    className={`masthead-nav-link ${isActive ? 'active' : ''}`}
                    onClick={(e) => {
                      e.preventDefault();
                      setMobileMenuOpen(false);
                      navigate(item.href);
                    }}
                  >
                    <Icon size={15} />
                    <span>{item.label}</span>
                    {item.page === 'local' && library.albums.length > 0 && (
                      <em className="nav-count-chip">{formatNumber(library.albums.length)}</em>
                    )}
                  </a>
                );
              })}

              <a
                href="#settings"
                data-page="settings"
                className={`masthead-nav-link mobile-only-link ${
                  activeRootPage === 'settings' ? 'active' : ''
                }`}
                onClick={(e) => {
                  e.preventDefault();
                  setMobileMenuOpen(false);
                  navigate('#settings');
                }}
              >
                <Settings size={15} />
                <span>偏好设置</span>
              </a>
            </div>
          </nav>

          {/* Right: Command Omnibox + Live Transfer Capsule + Theme + Settings + Auth */}
          <div className="masthead-utility-cluster">
            <button
              type="button"
              id="nav-quick-search"
              className="masthead-omnibox-btn"
              onClick={onOpenCommandPalette}
              title="全域检索与指令台 (⌘K 或 /)"
            >
              <Search size={14} />
              <span className="omnibox-placeholder">检索馆藏、全站或输入 JM 编号…</span>
              <kbd className="omnibox-kbd">⌘K</kbd>
            </button>

            <button
              ref={dlTriggerRef}
              type="button"
              id="nav-dl-trigger"
              className={`masthead-transfer-pill ${transfers.activeCount > 0 ? 'is-active' : ''}`}
              title="打开传输队列抽屉"
              aria-label="打开下载队列"
              aria-expanded={transfers.drawerOpen}
              onClick={() => setTransferDrawerOpen(!transfers.drawerOpen)}
            >
              <span className="transfer-pulse-dot" aria-hidden="true" />
              <Download size={15} />
              {transfers.aggregateSpeed && transfers.activeCount > 0 && (
                <span className="transfer-speed-text">{transfers.aggregateSpeed}</span>
              )}
              <span
                id="download-badge"
                className={`masthead-badge ${transfers.activeCount > 0 ? '' : 'hidden'}`}
              >
                {transfers.activeCount}
              </span>
            </button>

            <label className="masthead-theme-capsule" title={`网站主题 · ${theme.mode}`}>
              <SunMoon size={14} aria-hidden="true" />
              <select
                id="theme-mode"
                aria-label="网站主题"
                value={theme.mode}
                onChange={(e) => setThemeMode(e.target.value as ThemeMode)}
              >
                <option value="auto">{autoThemeLabel}</option>
                <option value="light">固定浅色</option>
                <option value="dark">固定深色</option>
              </select>
            </label>

            <a
              href="#settings"
              className={`masthead-icon-btn desktop-only-btn ${
                route.page === 'settings' ? 'active' : ''
              }`}
              title="偏好设置"
              aria-label="偏好设置"
              onClick={(e) => {
                e.preventDefault();
                navigate('#settings');
              }}
            >
              <Settings size={16} />
            </a>

            {auth.loggedIn ? (
              <a
                href="#favorites"
                id="nav-user-info"
                className="masthead-account-pill logged-in"
                title={`已登录账号：${auth.username}`}
                onClick={(e) => {
                  e.preventDefault();
                  navigate('#favorites');
                }}
              >
                <User size={13} />
                <span>{auth.username}</span>
              </a>
            ) : (
              <a
                href="#favorites"
                id="nav-login-btn"
                className="masthead-account-pill"
                title="登录 JM 账号"
                onClick={(e) => {
                  e.preventDefault();
                  navigate('#favorites');
                }}
              >
                登录
              </a>
            )}
          </div>
        </div>
      </header>

      {mobileMenuOpen && (
        <div
          className="folio-backdrop mobile-nav-backdrop"
          onClick={() => setMobileMenuOpen(false)}
          aria-hidden="true"
        />
      )}
    </>
  );
};

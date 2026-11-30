import React, { useEffect, useState } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';

export interface PaginationProps {
  currentPage: number;
  pageCount: number;
  totalItems?: number;
  onPageChange: (page: number) => void;
}

export const Pagination: React.FC<PaginationProps> = ({
  currentPage: requestedPage,
  pageCount,
  totalItems,
  onPageChange,
}) => {
  const [jumpText, setJumpText] = useState('');
  const currentPage = Math.max(1, Math.min(pageCount, Math.trunc(requestedPage) || 1));

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'SELECT' ||
          target.tagName === 'TEXTAREA' ||
          target.isContentEditable)
      ) {
        return;
      }
      if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
      if ((e.key === '[' || e.key === ']') &&
          Array.from(document.querySelectorAll<HTMLElement>('[role="dialog"], dialog[open]'))
            .some((dialog) => dialog.getClientRects().length > 0 && getComputedStyle(dialog).visibility === 'visible')) {
        return;
      }
      if (e.key === '[' && currentPage > 1) {
        e.preventDefault();
        onPageChange(currentPage - 1);
      } else if (e.key === ']' && currentPage < pageCount) {
        e.preventDefault();
        onPageChange(currentPage + 1);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [currentPage, pageCount, onPageChange]);

  if (pageCount <= 1) return null;

  const pages: Array<number | 'ellipsis-left' | 'ellipsis-right'> = [];
  const windowRadius = 2;
  const start = Math.max(2, currentPage - windowRadius);
  const end = Math.min(pageCount - 1, currentPage + windowRadius);

  pages.push(1);
  if (start > 2) pages.push('ellipsis-left');
  for (let p = start; p <= end; p++) pages.push(p);
  if (end < pageCount - 1) pages.push('ellipsis-right');
  if (pageCount > 1) pages.push(pageCount);

  const handleJump = (e: React.FormEvent) => {
    e.preventDefault();
    const num = Number(jumpText.trim());
    if (Number.isFinite(num) && num >= 1 && num <= pageCount) {
      onPageChange(Math.floor(num));
      setJumpText('');
    }
  };

  return (
    <>
      {/* Subtle fixed edge page turners on wide viewports */}
      <button
        type="button"
        id="page-nav-prev"
        className="folio-edge-pager prev"
        disabled={currentPage <= 1}
        onClick={() => onPageChange(currentPage - 1)}
        title="上一页 ([)"
        aria-label="上一页"
      >
        <ChevronLeft size={18} />
        <span>{currentPage > 1 ? `${currentPage - 1}/${pageCount}` : ''}</span>
      </button>

      <button
        type="button"
        id="page-nav-next"
        className="folio-edge-pager next"
        disabled={currentPage >= pageCount}
        onClick={() => onPageChange(currentPage + 1)}
        title="下一页 (])"
        aria-label="下一页"
      >
        <ChevronRight size={18} />
        <span>{currentPage < pageCount ? `${currentPage + 1}/${pageCount}` : ''}</span>
      </button>

      <nav className="folio-pagination" aria-label="分页导航">
        <button
          type="button"
          className="folio-page-btn nav"
          disabled={currentPage <= 1}
          onClick={() => onPageChange(currentPage - 1)}
        >
          <ChevronLeft size={15} /> 上一页
        </button>

        <div className="folio-page-numbers">
          {pages.map((item) =>
            typeof item === 'string' ? (
              <span key={item} className="folio-page-ellipsis">
                …
              </span>
            ) : (
              <button
                key={item}
                type="button"
                className={`folio-page-btn ${item === currentPage ? 'active' : ''}`}
                aria-current={item === currentPage ? 'page' : undefined}
                onClick={() => onPageChange(item)}
              >
                {item}
              </button>
            )
          )}
        </div>

        <button
          type="button"
          className="folio-page-btn nav"
          disabled={currentPage >= pageCount}
          onClick={() => onPageChange(currentPage + 1)}
        >
          下一页 <ChevronRight size={15} />
        </button>

        <span className="folio-page-colophon">
          共 {pageCount} 页{typeof totalItems === 'number' && totalItems > 0 ? ` · ${totalItems.toLocaleString()} 项` : ''}
        </span>

        {pageCount > 7 && (
          <form className="folio-page-jump" onSubmit={handleJump}>
            <input
              type="number"
              min={1}
              max={pageCount}
              value={jumpText}
              onChange={(e) => setJumpText(e.target.value)}
              placeholder="页码"
              aria-label="跳转页码"
            />
            <button type="submit" className="folio-btn subtle sm">
              跳转
            </button>
          </form>
        )}
      </nav>
    </>
  );
};

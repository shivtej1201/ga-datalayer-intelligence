import React, { ReactNode, memo, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Empty, ErrorBox, Loading } from './ui';

function useNarrow(query = '(max-width: 720px)') {
  const get = () => typeof window !== 'undefined' && !!window.matchMedia && window.matchMedia(query).matches;
  const [narrow, setNarrow] = useState(get);
  useEffect(() => {
    if (!window.matchMedia) return;
    const mq = window.matchMedia(query);
    const on = () => setNarrow(mq.matches);
    mq.addEventListener('change', on);
    return () => mq.removeEventListener('change', on);
  }, [query]);
  return narrow;
}

export interface Column<T> {
  key: string;
  label: string;
  width?: string;            // CSS grid track, e.g. 'minmax(0,2fr)' or '90px'
  render?: (row: T) => ReactNode;
  className?: string;
  hideMobile?: boolean;
}

interface Props<T> {
  rows: T[];
  columns: Column<T>[];
  rowKey: (row: T) => string | number;
  onRowClick?: (row: T) => void;
  rowHeight?: number;
  height?: number;
  loading?: boolean;
  error?: Error | null;
  hasMore?: boolean;
  onLoadMore?: () => void;
  total?: number;
  empty?: ReactNode;
  retry?: () => void;
}

/** Windowed table: only the visible rows (+ overscan) are in the DOM, and the next
 *  server page is requested as the user nears the end. 10k rows render as ~30 nodes. */
function VirtualTableInner<T>({ rows, columns: allColumns, rowKey, onRowClick, rowHeight = 40, height = 520, loading, error, hasMore,
  onLoadMore, total, empty, retry }: Props<T>) {
  const narrow = useNarrow();
  // On phones, low-priority columns are removed from the grid itself (not just hidden) so tracks stay aligned.
  const columns = narrow ? allColumns.filter(c => !c.hideMobile) : allColumns;
  const ref = useRef<HTMLDivElement>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewH, setViewH] = useState(height);
  const template = columns.map(c => c.width || 'minmax(0,1fr)').join(' ');

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => setViewH(el.clientHeight || height));
    ro.observe(el);
    return () => ro.disconnect();
  }, [height]);

  const onScroll = useCallback((e: React.UIEvent<HTMLDivElement>) => {
    const el = e.currentTarget;
    setScrollTop(el.scrollTop);
    if (hasMore && onLoadMore && el.scrollTop + el.clientHeight > el.scrollHeight - rowHeight * 10) onLoadMore();
  }, [hasMore, onLoadMore, rowHeight]);

  const overscan = 8;
  const start = Math.max(0, Math.floor(scrollTop / rowHeight) - overscan);
  const end = Math.min(rows.length, Math.ceil((scrollTop + viewH) / rowHeight) + overscan);
  const visible = rows.slice(start, end);

  return (
    <div className="vtable">
      <div className="vrow th" style={{ gridTemplateColumns: template }} role="row">
        {columns.map(c => <span key={c.key} role="columnheader">{c.label}</span>)}
      </div>
      {error && <ErrorBox error={error} retry={retry} />}
      {!error && !loading && rows.length === 0 && <Empty>{empty || 'No rows match the current filters.'}</Empty>}
      <div ref={ref} className="vbody" style={{ height: Math.min(height, Math.max(rows.length, 3) * rowHeight) }} onScroll={onScroll} role="rowgroup" data-testid="vbody">
        <div style={{ height: rows.length * rowHeight, position: 'relative' }}>
          {visible.map((r, i) => (
            <div key={rowKey(r)} role="row" className={'vrow' + (onRowClick ? ' clickable' : '')}
              style={{ gridTemplateColumns: template, position: 'absolute', top: (start + i) * rowHeight, height: rowHeight, left: 0, right: 0 }}
              onClick={onRowClick ? () => onRowClick(r) : undefined}
              onKeyDown={onRowClick ? e => (e.key === 'Enter') && onRowClick(r) : undefined}
              tabIndex={onRowClick ? 0 : undefined}>
              {columns.map(c => (
                <span key={c.key} className={c.className}>
                  {c.render ? c.render(r) : String((r as any)[c.key] ?? '—')}
                </span>
              ))}
            </div>
          ))}
        </div>
      </div>
      <div className="vfoot">
        {loading ? <Loading /> : <span>{rows.length.toLocaleString()}{total != null ? ` of ${total.toLocaleString()}` : ''} rows</span>}
        {hasMore && !loading && <button className="link" onClick={onLoadMore}>Load more</button>}
      </div>
    </div>
  );
}

export const VirtualTable = memo(VirtualTableInner) as typeof VirtualTableInner;

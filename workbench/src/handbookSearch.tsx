import { useStaticSearch } from "fumadocs-core/search/client/orama-static";
import { useEffect, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { handbookExcerpt } from "./handbookExcerpt";

// Both editions use the static database exported by Fumadocs. Keep the excerpt plain text
// and link individual rows even when the search hook groups them into a table.
export default function HandbookSearch({term, from, pending, empty, failure, href, select, failed}: {
  term: string;
  from: string;
  pending: ReactNode;
  empty: ReactNode;
  failure: ReactNode;
  href?: (url: string) => string;
  select?: () => void;
  failed?: () => void;
}) {
  const {search, onSearchChange, isLoading, data, error} = useStaticSearch({from, delayMs: 140});
  useEffect(() => onSearchChange(term), [term, onSearchChange]);
  const loading = search !== term || isLoading;
  useEffect(() => {
    if (!loading && error) failed?.();
  }, [loading, error, failed]);
  if (loading) return pending;
  if (error) return failure;
  const hits = data?.items.flatMap(item => item.type === "table" ? item.rows : [item]) ?? [];
  if (!hits.length) return empty;
  return hits.slice(0, 16).map(hit =>
    <a key={hit.id} href={href ? href(hit.url) : hit.url} onClick={select}>{handbookExcerpt(hit.content, term)}</a>);
}

// The portable edition mounts only the results, after the first nonempty query.
export function publicSearch(output: HTMLElement) {
  const root = createRoot(output);
  const source = new URL("search.json", location.href);
  // Fumadocs caches the database promise by URL, including rejected downloads.
  let retries = 0;
  const failed = () => source.searchParams.set("retry", String(++retries));
  return (term: string) => root.render(term ? <HandbookSearch
    term={term} from={source.href} failed={failed}
    pending={output.dataset.pending} empty={output.dataset.empty} failure={output.dataset.error}
  /> : null);
}

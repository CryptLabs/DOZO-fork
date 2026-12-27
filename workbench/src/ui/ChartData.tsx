import { useState, type ReactNode } from "react";
import { Dialog } from "./index";

export type ChartRows = {headers:string[]; rows:ReactNode[][]};
const pageSize = 100;

// Build rows only when the dialog opens. Keep the live source authoritative, including when a reader loses access.
export function ChartData({label, read}: {label:string; read:() => ChartRows}) {
  const [page, setPage] = useState<number | null>(null);
  const values = page === null ? null : read();
  const count = values?.rows.length ?? 0;
  const index = Math.min(page ?? 0, Math.max(0, Math.ceil(count / pageSize) - 1));
  const start = index * pageSize;
  return <>
    <button className="text-btn plot-data" type="button" aria-haspopup="dialog" title={label}
      onClick={() => setPage(0)}>Show data table</button>
    {values && <Dialog open title="Chart data" subtitle={label} wide onClose={() => setPage(null)}>
      {!count ? <p>No samples to show.</p> : <>
        {count > pageSize && <div className="page-tools" aria-label="Chart data pages" role="group">
          <button type="button" className="btn sm" disabled={!index} onClick={() => setPage(index - 1)}>Previous</button>
          <span role="status">{start + 1}–{Math.min(start + pageSize, count)} of {count}</span>
          <button type="button" className="btn sm" disabled={start + pageSize >= count} onClick={() => setPage(index + 1)}>Next</button>
        </div>}
        <div className="table-scroll" tabIndex={0}>
          <table className="data-table" aria-label={label}>
            <thead><tr>{values.headers.map((name, column) => <th scope="col" key={column}>{name}</th>)}</tr></thead>
            <tbody>{values.rows.slice(start, start + pageSize).map((row, i) => <tr key={i}>
              {row.map((value, column) => column
                ? <td className="mono" key={column}>{value ?? "—"}</td>
                : <th scope="row" key={column}>{value ?? "—"}</th>)}
            </tr>)}</tbody>
          </table>
        </div>
      </>}
    </Dialog>}
  </>;
}

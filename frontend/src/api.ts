export async function api<T = any>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, init);
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`;
    try { msg = (await r.json()).detail ?? msg; } catch { /* keep status text */ }
    throw new Error(msg);
  }
  return r.json();
}

export const fmt = (n: number | null | undefined, d = 0) =>
  n == null ? "—" : n.toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: d });

export const bytes = (b: number) => {
  const u = ["B", "KiB", "MiB", "GiB"]; let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return `${b.toFixed(i ? 1 : 0)} ${u[i]}`;
};

export type Product = {
  name: string; tagline: string; description: string[]; pipeline: string[];
  use_cases: { id: number; title: string; data: string }[];
  versions: Record<string, string>;
};
export type Stage = { name: string; status: "complete" | "not_run"; metrics: [string, string | number][]; detail: string };

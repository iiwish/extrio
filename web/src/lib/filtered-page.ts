// For filters absent from the numbered API. Preserve server order and only retain
// the requested page (plus a final partial page for out-of-range URLs).
export async function filteredPage<T>(
  page: number, limit: number, batchSize: number,
  load: (page: number, limit: number) => Promise<{ items: T[]; total?: number }>,
  matches: (row: T) => boolean,
) {
  const first = await load(1, batchSize)
  const batches = Math.ceil((first.total ?? first.items.length) / batchSize)
  let total = 0
  let last: T[] = []
  const selected: T[] = []
  for (let index = 1; index <= Math.max(1, batches); index++) {
    const batch = index === 1 ? first : await load(index, batchSize)
    if (!batch.items.length) break
    for (const row of batch.items) {
      if (!matches(row)) continue
      if (total % limit === 0) last = []
      last.push(row)
      if (Math.floor(total / limit) + 1 === page) selected.push(row)
      total++
    }
  }
  const totalPages = Math.max(1, Math.ceil(total / limit))
  return { ...first, items: page > totalPages ? last : selected, total,
    pagination: { page: Math.min(page, totalPages), pageSize: limit, total, totalPages } }
}

/** Quantiles use linear interpolation at (n - 1) × probability. */
function quantile(sorted: readonly number[], probability: number): number {
  const position = (sorted.length - 1) * probability;
  const lower = Math.floor(position);
  return sorted[lower]! + (sorted[Math.ceil(position)]! - sorted[lower]!) * (position - lower);
}

export function boxplotBootstrapCI(values: readonly number[], seed = 42, resamples = 500) {
  const sorted = values.filter(Number.isFinite).sort((a, b) => a - b);
  const n = sorted.length;
  if (!n) {
    return { n, min: null, q1: null, median: null, ciLow: null, ciHigh: null, q3: null, max: null, mean: null };
  }
  let state = seed >>> 0;
  const sample = new Uint32Array(n);
  const iterations = Number.isFinite(resamples) ? Math.max(1, Math.floor(resamples)) : 500;
  const distribution = Array.from({ length: n === 1 ? 1 : iterations }, () => {
    for (let i = 0; i < n; i++) {
      state = (Math.imul(1664525, state) + 1013904223) >>> 0;
      sample[i] = Math.floor(state * n / 2 ** 32);
    }
    sample.sort();
    return (sorted[sample[Math.floor((n - 1) / 2)]!]! + sorted[sample[Math.floor(n / 2)]!]!) / 2;
  }).sort((a, b) => a - b);
  return {
    n, min: sorted[0]!, q1: quantile(sorted, 0.25), median: quantile(sorted, 0.5),
    ciLow: quantile(distribution, 0.025), ciHigh: quantile(distribution, 0.975),
    q3: quantile(sorted, 0.75), max: sorted[n - 1]!, mean: sorted.reduce((sum, value) => sum + value, 0) / n,
  };
}

export function wilsonCI(successes: number, total: number) {
  const k = successes;
  const n = total;
  if (!n) return { k, n, rate: null, ciLow: null, ciHigh: null };
  const z = 1.959963984540054;
  const rate = k / n;
  const denominator = 1 + z ** 2 / n;
  const center = (rate + z ** 2 / (2 * n)) / denominator;
  const halfWidth = z * Math.sqrt((rate * (1 - rate) + z ** 2 / (4 * n)) / n) / denominator;
  return { k, n, rate, ciLow: Math.max(0, center - halfWidth), ciHigh: Math.min(1, center + halfWidth) };
}

function ranks(values: number[]): Float64Array {
  const order = values.map((_, index) => index).sort((a, b) => values[a]! - values[b]!);
  const output = new Float64Array(values.length);
  for (let start = 0; start < order.length;) {
    let end = start + 1;
    while (end < order.length && values[order[end]!] === values[order[start]!]) end++;
    const rank = (start + end - 1) / 2;
    for (let index = start; index < end; index++) output[order[index]!] = rank;
    start = end;
  }
  return output;
}

/** Ranks pairwise-complete samples. A constant series has undefined correlation. */
export function spearmanRho(xs: readonly (number | null)[], ys: readonly (number | null)[]) {
  const x: number[] = [];
  const y: number[] = [];
  for (let i = 0; i < Math.min(xs.length, ys.length); i++) {
    if (Number.isFinite(xs[i]) && Number.isFinite(ys[i])) {
      x.push(xs[i]!);
      y.push(ys[i]!);
    }
  }
  const n = x.length;
  const rx = ranks(x);
  const ry = ranks(y);
  const mean = (n - 1) / 2;
  let xx = 0, yy = 0, xy = 0;
  for (let i = 0; i < n; i++) {
    const dx = rx[i]! - mean;
    const dy = ry[i]! - mean;
    xx += dx * dx;
    yy += dy * dy;
    xy += dx * dy;
  }
  return { n, rho: xx && yy ? Math.max(-1, Math.min(1, xy / Math.sqrt(xx * yy))) : null };
}

export function signedSymlog(x: number, linthresh = 10): number {
  return Math.sign(x) * Math.log1p(Math.abs(x) / linthresh);
}

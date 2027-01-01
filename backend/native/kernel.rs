use std::slice::{from_raw_parts as view, from_raw_parts_mut as edit};

#[no_mangle]
pub extern "C" fn hxscope_abi() -> u32 {
    2
}

// Match NumPy's pairwise reduction for short contiguous arrays.
fn total(x: &[f64]) -> f64 {
    if x.len() < 8 {
        return x.iter().sum();
    }
    if x.len() > 128 {
        let h = x.len() / 16 * 8;
        return total(&x[..h]) + total(&x[h..]);
    }
    let mut a = [0.; 8];
    let mut chunks = x.chunks_exact(8);
    for v in &mut chunks {
        for i in 0..8 {
            a[i] += v[i]
        }
    }
    let v = ((a[0] + a[1]) + (a[2] + a[3])) + ((a[4] + a[5]) + (a[6] + a[7]));
    chunks.remainder().iter().fold(v, |acc, b| acc + b)
}
fn sign(x: f64) -> f64 {
    if x < 0. {
        -1.
    } else {
        1.
    }
}
fn bounded(mut a: f64, mut b: f64, mut loss: impl FnMut(f64) -> f64) -> f64 {
    let golden = (3. - 5f64.sqrt()) * 0.5;
    let mut x = a + golden * (b - a);
    let mut fx = loss(x);
    let (mut u, mut v, mut fu, mut fv) = (x, x, fx, fx);
    let (mut step, mut span) = (0f64, 0f64);
    for _ in 1..500 {
        let mid = (a + b) * 0.5;
        let tol = 2.2e-16_f64.sqrt() * x.abs() + 1e-5 / 3.;
        if (x - mid).abs() <= 2. * tol - (b - a) * 0.5 {
            break;
        }
        let mut bisect = true;
        if span.abs() > tol {
            let c = (x - u) * (fx - fv);
            let d = (x - v) * (fx - fu);
            let mut num = (x - v) * d - (x - u) * c;
            let den = 2. * (d - c);
            if den > 0. {
                num = -num
            }
            let den = den.abs();
            let prev = span;
            span = step;
            if num.abs() < (0.5 * den * prev).abs() && num > den * (a - x) && num < den * (b - x) {
                step = num / den;
                if x + step - a < 2. * tol || b - (x + step) < 2. * tol {
                    step = tol * sign(mid - x)
                }
                bisect = false;
            }
        }
        if bisect {
            span = if x >= mid { a - x } else { b - x };
            step = golden * span
        }
        let z = x + sign(step) * step.abs().max(tol);
        let fz = loss(z);
        if fz <= fx {
            if z >= x {
                a = x
            } else {
                b = x
            }
            (v, fv, u, fu, x, fx) = (u, fu, x, fx, z, fz);
        } else {
            if z < x {
                a = z
            } else {
                b = z
            }
            if fz <= fu || u == x {
                (v, fv, u, fu) = (u, fu, z, fz)
            } else if fz <= fv || v == x || v == u {
                (v, fv) = (z, fz)
            }
        }
    }
    x
}

type Gamma = extern "C" fn(f64, i32) -> f64;
type Objective = extern "C" fn(i32, f64) -> f64;

// NumPy's vector math and reduction order depend on the host CPU.
const LOGS: i32 = -1;
const EVALUATE: i32 = -2;

#[no_mangle]
pub unsafe extern "C" fn fit(
    n: usize,
    ss: f64,
    objective: Objective,
    rho: &mut f64,
    gamma: Gamma,
    scratch: *mut f64,
) -> f64 {
    let g = |x| gamma(x, 0);
    let size = n as f64;
    let lc: Vec<_> = (0..=n)
        .map(|i| g(size + 1.) - g(i as f64 + 1.) - g((n - i) as f64 + 1.))
        .collect();
    let score = |p: f64, r: f64, grid: i32| {
        if grid >= 0 {
            return objective(grid, p);
        }
        if r > 1e-6 {
            let p = p.clamp(1e-5, 1. - 1e-5);
            let scale = (1. - r) / r;
            let (a, b) = (p * scale, (1. - p) * scale);
            let denom = g(a) + g(b) - g(a + b);
            let z = g(size + a + b);
            let mut mx = f64::NEG_INFINITY;
            let m = edit(scratch, n + 1);
            for i in 0..=n {
                let t = g(i as f64 + a) + g((n - i) as f64 + b) - z;
                m[i] = lc[i] + t - denom;
                mx = mx.max(m[i]);
            }
            for t in m.iter_mut() {
                *t -= mx
            }
        } else if p <= 1e-9 || p >= 1. - 1e-9 {
            return objective(if p <= 1e-9 { 0 } else { 20 }, p);
        } else {
            objective(LOGS, p);
            let m = edit(scratch, n + 1);
            let (a, b) = (m[0], m[1]);
            for i in 0..=n {
                m[i] = lc[i] + i as f64 * a + (n - i) as f64 * b
            }
        }
        objective(EVALUATE, p)
    };
    let (mut best, mut ix) = (f64::INFINITY, 0usize);
    for i in 0..=20 {
        let loss = score(i as f64 * 0.05, 0., i as i32);
        if loss < best {
            best = loss;
            ix = i
        }
    }
    let mut p = bounded(
        ix.saturating_sub(1) as f64 * 0.05,
        (ix + 1).min(20) as f64 * 0.05,
        |x| score(x, 0., -1),
    );
    best = score(p, 0., -1);
    *rho = 0.;
    if n >= 6 && ss > 1e-12 && 1. - best / ss < 0.97 {
        for r in [0.02, 0.05, 0.10, 0.18, 0.30] {
            let z = bounded((p - 0.15).max(0.01), (p + 0.15).min(0.99), |x| {
                score(x, r, -1)
            });
            let s = score(z, r, -1);
            if s < best * 0.98 {
                best = s;
                p = z;
                *rho = r
            }
        }
    }
    p
}

const N: usize = 41;
fn grid(i: usize) -> f64 {
    i as f64 * 2. - 40.
}
fn quant(x: &mut [f64], p: f64) -> f64 {
    x.sort_unstable_by(f64::total_cmp);
    let pos = (x.len() - 1) as f64 * p;
    let a = x[pos as usize];
    let b = x[pos.ceil() as usize];
    let t = pos.fract();
    if t < 0.5 {
        a + (b - a) * t
    } else {
        b - (b - a) * (1. - t)
    }
}
fn med(x: &mut [f64]) -> f64 {
    x.sort_unstable_by(f64::total_cmp);
    (x[(x.len() - 1) / 2] + x[x.len() / 2]) * 0.5
}
fn maxidx(y: &[f64], center: f64, width: f64) -> Option<usize> {
    let mut v = f64::NEG_INFINITY;
    let mut peak = None;
    for (i, &x) in y.iter().enumerate() {
        if (grid(i) - center).abs() <= width && x > v {
            peak = Some(i);
            v = x
        }
    }
    peak
}
fn refine(y: &[f64], i: usize) -> f64 {
    if i == 0 || i == N - 1 {
        return grid(i);
    }
    let d = y[i - 1] - 2. * y[i] + y[i + 1];
    let delta = if d.abs() > 1e-12 {
        0.5 * (y[i - 1] - y[i + 1]) / d
    } else {
        0.
    };
    grid(i) + delta.clamp(-0.5, 0.5) * 2.
}
fn flanks(y: &[f64], offset: f64) -> Vec<f64> {
    y.iter()
        .enumerate()
        .filter(|(i, _)| (grid(*i) - offset).abs() >= 20.)
        .map(|(_, &v)| v)
        .collect()
}
fn height(y: &[f64]) -> f64 {
    y.iter().copied().fold(0., f64::max)
}
struct Peak {
    k: usize,
    offset: f64,
    width: f64,
    h: f64,
}
fn measure(y: &[f64], k: usize, defect: f64) -> Option<Peak> {
    let h = height(y);
    if h <= 0. {
        return None;
    }
    let i = maxidx(y, 0., 32.)?;
    let bg = quant(&mut flanks(y, grid(i)), 0.25);
    let mut net = [0.; N];
    for j in 0..N {
        net[j] = (y[j] - bg).max(0.)
    }
    if net[i] < (bg * 5.).max(h * 0.15).max(100.) || net[i] < net[i - 1] || net[i] < net[i + 1] {
        return None;
    }
    let offset = refine(&net, i) - defect;
    if offset.abs() > 32. {
        return None;
    }
    let half = net[i] * 0.5;
    let (mut l, mut r) = (i, i);
    while l > 0 && net[l] > half {
        l -= 1
    }
    while r < N - 1 && net[r] > half {
        r += 1
    }
    let left = grid(l) + (half - net[l]) / (net[l + 1] - net[l]).max(1e-9) * 2.;
    let right = grid(r) - (half - net[r]) / (net[r - 1] - net[r]).max(1e-9) * 2.;
    let width = right - left;
    if !(4.0..=36.0).contains(&width) {
        return None;
    }
    Some(Peak {
        k,
        offset,
        width,
        h,
    })
}
#[derive(Default)]
struct Cluster {
    zero: f64,
    widths: Vec<f64>,
    adj: usize,
    max: f64,
}
fn cluster(peaks: &[Peak], logs: &[f64], limit: f64) -> Cluster {
    let mut best = Cluster::default();
    let mut score = -1.;
    for p in peaks.iter().filter(|p| p.offset.abs() <= limit) {
        let group: Vec<_> = peaks
            .iter()
            .filter(|q| q.offset.abs() <= limit && (q.offset - p.offset).abs() <= 5.)
            .collect();
        let adj = group.windows(2).filter(|w| w[0].k + 1 == w[1].k).count();
        let value = group.len() as f64
            + 1.2 * adj as f64
            + 0.08 * total(&group.iter().map(|q| logs[q.k]).collect::<Vec<_>>());
        if value > score {
            score = value;
            let w: Vec<_> = group.iter().map(|q| q.h.max(1.).sqrt()).collect();
            let zero = total(
                &group
                    .iter()
                    .zip(&w)
                    .map(|(q, x)| q.offset * x)
                    .collect::<Vec<_>>(),
            ) / total(&w);
            best = Cluster {
                zero,
                adj,
                widths: group.iter().map(|q| q.width).collect(),
                max: group.iter().map(|q| q.h).fold(0., f64::max),
            };
        }
    }
    best
}
fn calibrate(
    profiles: &[f64],
    defects: &[f64],
    logs: &[f64],
    count: usize,
    default: f64,
) -> (f64, f64) {
    let peaks: Vec<_> = profiles
        .chunks_exact(N)
        .take(count)
        .enumerate()
        .filter_map(|(k, y)| measure(y, k, defects[k]))
        .collect();
    let inner = cluster(&peaks, logs, 10.);
    let wide = cluster(&peaks, logs, 32.);
    let (ni, nw) = (inner.widths.len(), wide.widths.len());
    let req = if wide.zero.abs() > 18. {
        3
    } else if wide.zero.abs() > 10. {
        2
    } else {
        1
    };
    let dominant = wide.zero.abs() > 10.
        && nw >= req
        && wide.adj >= 2
        && (ni < 2
            || (inner.adj == 0 && wide.max >= inner.max * 2.)
            || (wide.max >= inner.max * 4. && nw >= ni));
    let mut chosen = if dominant || (ni < 2 && nw >= req) {
        wide
    } else {
        inner
    };
    let width = match chosen.widths.len() {
        0 => default,
        1 => (chosen.widths[0] + default) * 0.5,
        _ => med(&mut chosen.widths),
    };
    (chosen.zero, width)
}
fn centers(y: &[f64], bg: f64, noise: f64, hi: f64, sigma: f64) -> Option<Vec<f64>> {
    let mut candidates = Vec::new();
    let mut i = 1;
    while i < N - 1 {
        let first = i;
        if y[i] > y[i - 1] {
            while i < N - 1 && y[i + 1] == y[i] {
                i += 1
            }
            if i < N - 1 && y[i] > y[i + 1] && y[i] >= bg + 1.5 * noise {
                candidates.push((first + i) / 2)
            }
        }
        i += 1;
    }
    let distance = ((sigma * 0.9 / 2.).round_ties_even() as usize).max(2);
    candidates.sort_by(|&a, &b| y[a].total_cmp(&y[b]));
    // SciPy breaks distance ties using NumPy's platform-specific argsort.
    if candidates.windows(2).any(|ij| y[ij[0]] == y[ij[1]]) {
        return None;
    }
    let mut kept: Vec<usize> = Vec::new();
    for i in candidates.into_iter().rev() {
        if kept.iter().all(|&j| i.abs_diff(j) >= distance) {
            kept.push(i)
        }
    }
    kept.sort_unstable();
    let prom = (1.2 * noise).max(0.008 * (hi - bg).max(0.));
    let mut peaks = Vec::new();
    for i in kept {
        let (mut l, mut r) = (y[i], y[i]);
        for &x in y[..i].iter().rev() {
            if x > y[i] {
                break;
            }
            l = l.min(x)
        }
        for &x in &y[i + 1..] {
            if x > y[i] {
                break;
            }
            r = r.min(x)
        }
        if y[i] - l.max(r) >= prom {
            peaks.push(refine(y, i))
        }
    }
    for (i, j) in [(0, 2), (N - 1, N - 3)] {
        if y[i] > bg + 3. * noise && y[i] > y[j] {
            peaks.push(grid(i))
        }
    }
    Some(peaks)
}
type Solve = extern "C" fn(usize, usize, f64) -> f64;
fn log_gaussian(x: f64, mu: f64, sig: f64) -> f64 {
    let z = (x - mu) / sig;
    -0.5 * (z * z)
}
struct Solver {
    matrix: *mut f64,
    output: *const f64,
    solve: Solve,
}
impl Solver {
    fn model(&self, k: usize, mu: &[f64], sig: f64, best: f64) -> f64 {
        let n = mu.len() + 1;
        if n > N {
            return f64::NAN;
        }
        let b = unsafe { edit(self.matrix, N * n) };
        for i in 0..N {
            b[i * n] = 0.;
            for (j, &c) in mu.iter().enumerate() {
                b[i * n + 1 + j] = log_gaussian(grid(i), c, sig)
            }
        }
        (self.solve)(k, n, best)
    }
    fn result(&self) -> &[f64] {
        unsafe { view(self.output, 2 * N + 2) }
    }
    fn channel(&self, k: usize, y: &[f64], offset: f64, sigma: f64) -> f64 {
        let hi = height(y);
        if hi <= 0. {
            return 0.;
        }
        let tol = 6.5f64.max(0.85 * sigma);
        let mut low = flanks(y, offset);
        if low.len() < 4 {
            return f64::NAN;
        }
        let q = quant(&mut low, 0.5);
        low.retain(|&v| v <= q);
        let bg = med(&mut low);
        for v in &mut low {
            *v = (*v - bg).abs()
        }
        let noise = (1.4826 * med(&mut low))
            .max(bg * 0.08)
            .max(hi * 1e-4)
            .max(1e-6);
        let Some(peaks) = centers(y, bg, noise, hi, sigma) else {
            return f64::NAN;
        };
        let near = peaks
            .iter()
            .copied()
            .filter(|v| (v - offset).abs() <= tol)
            .min_by(|a, b| (a - offset).abs().total_cmp(&(b - offset).abs()));
        let sep = (0.85 * sigma).max(4.5);
        let mut mu = vec![near.unwrap_or(offset)];
        for c in peaks {
            if mu.iter().all(|x| (x - c).abs() >= sep) {
                mu.push(c)
            }
        }
        let mut best = f64::INFINITY;
        let mut sig = sigma;
        let sigmas = [sigma * 0.9, sigma, sigma * 1.12];
        let widths = if near.is_some() && mu.len() == 1 {
            &sigmas[..]
        } else {
            &sigmas[1..2]
        };
        for &s in widths {
            let r = self.model(k, &mu, s, best);
            if r < best {
                best = r;
                sig = s
            }
        }
        if !best.is_finite() {
            return f64::NAN;
        }
        if mu.len() > 1 {
            let w = self.result();
            let mut clean = [0.; N];
            for i in 0..N {
                clean[i] = (y[i] - w[2 + N + i] - w[0]).max(0.)
            }
            if let Some(p) = maxidx(&clean, offset, 5.).filter(|&i| clean[i] > 0.) {
                let c = refine(&clean, p);
                if (c - offset).abs() <= tol {
                    mu[0] = c;
                    let target = unsafe { edit(self.matrix, N) };
                    for (i, t) in target.iter_mut().enumerate() {
                        *t = log_gaussian(grid(i), c, sig)
                    }
                    // A single column requests just the target model for refinement.
                    (self.solve)(k, 1, 0.);
                    let target = unsafe { view(self.matrix, N) };
                    for i in 0..N {
                        clean[i] = (y[i] - w[1] * target[i] - w[0]).max(0.)
                    }
                    for ic in &mut mu[1..] {
                        if let Some(j) = maxidx(&clean, *ic, 4.).filter(|&i| clean[i] > 0.) {
                            *ic = refine(&clean, j)
                        }
                    }
                    self.model(k, &mu, sig, f64::INFINITY);
                }
            }
        }
        let w = self.result();
        let mut resid: Vec<_> = (0..N)
            .filter(|&i| (grid(i) - offset).abs() >= 20.)
            .map(|i| (y[i] - w[i + 2]).abs())
            .collect();
        let eff = (1.4826 * med(&mut resid))
            .max(if w[0] > 0. {
                noise.min(w[0] * 0.08 + hi * 1e-4)
            } else {
                noise
            })
            .max(hi * 1e-4)
            .max(1e-6);
        if w[1] / eff < if near.is_some() { 2.5 } else { 4. } {
            0.
        } else {
            w[1] * sig * (2. * std::f64::consts::PI).sqrt() / 2.
        }
    }
}
#[no_mangle]
pub unsafe extern "C" fn deconv(
    k: usize,
    cal: usize,
    profiles: *const f64,
    def: *const f64,
    logs: *const f64,
    default: f64,
    out: *mut f64,
    matrix: *mut f64,
    output: *const f64,
    solve: Solve,
) {
    // All buffers belong to the calling thread and are live only for this call.
    let data = view(profiles, k * N);
    let defects = view(def, k);
    let result = edit(out, k + 2);
    let (zero, width) = calibrate(data, defects, view(logs, k), cal, default);
    result[k] = zero;
    result[k + 1] = width;
    let sigma = (width / 2.35482).clamp(3., 13.5);
    let solver = Solver {
        matrix,
        output,
        solve,
    };
    for (i, y) in data.chunks_exact(N).enumerate() {
        result[i] = solver.channel(i, y, zero + defects[i], sigma)
    }
}

//! Quasi-static inversion charge of a uniform, constant-mobility long channel.
//! The model has no depletion or weak-inversion charge. Overlap and junction
//! charges are handled separately.

/// Rows are gate and physical drain, columns are Q, dQ/dVgs, dQ/dVds.
/// Voltages use NMOS polarity and the threshold is already subtracted.
/// The source takes the negative sum of the two rows by KCL.
pub(super) fn terminal_charges(overdrive_gs: f64, vds: f64, cox_wl: f64) -> [[f64; 3]; 2] {
    // Positive local overdrives at the two ends. Pinch-off clamps the
    // lower end to zero. This also handles reverse operation without a
    // discontinuous change of reference at Vds = 0.
    let a = overdrive_gs.max(0.);
    let b = (overdrive_gs - vds).max(0.);
    let scale = a.max(b);
    if scale == 0. {
        // Use the off-side small signal limit at the threshold corner.
        return [[0.; 3]; 2];
    }

    // At x in [0,1], constant drift current gives u(x)^2=(1-x)a²+x b².
    // Ward-Dutton partition: Qg/C = integral(u), Qd/C = -integral(x*u).
    // Integrate before differentiating. With t=a+b these integrals give
    // 2(a²+ab+b²)/(3t) and -2(2a³+4a²b+6ab²+3b³)/(15t²).
    // Evaluate their slopes in scaled coordinates to avoid powers of t,
    // and avoid division by (a-b) even for identical source and drain.
    let (x, y) = (a / scale, b / scale);
    let (x, y) = (x / (x + y), y / (x + y));
    let row = |da: f64, db: f64| {
        // Q is homogeneous of degree one in a and b. Each partial
        // vanishes at its clamped end, so the chain rule holds there too.
        [cox_wl * (a * da + b * db), cox_wl * (da + db), -cox_wl * db]
    };
    [
        row(2. / 3. * x * (x + 2. * y), 2. / 3. * y * (y + 2. * x)),
        row(
            -4. / 15. * x * (x * x + 3. * x * y + y * y),
            -2. / 15. * y * (8. * x * x + 9. * x * y + 3. * y * y),
        ),
    ]
}

#[cfg(test)]
mod tests {
    use super::terminal_charges;

    fn near(actual: f64, expected: f64, tol: f64) {
        assert!((actual - expected).abs() <= tol, "{actual} vs {expected}");
    }

    #[test]
    fn cutoff_uniform_channel_and_pinch_off_limits() {
        for (gs, ds) in [(-1., -0.5), (-1., 2.), (0., 0.)] {
            assert_eq!(terminal_charges(gs, ds, 2.), [[0.; 3]; 2]);
        }
        for (gs, ds, expected) in [
            (2., 0., [[2., 1., -0.5], [-1., -0.5, 1. / 3.]]),
            (3., 4., [[2., 2. / 3., 0.], [-0.8, -4. / 15., 0.]]),
            (-1., -4., [[2., 2. / 3., -2. / 3.], [-1.2, -0.4, 0.4]]),
        ] {
            for (actual, ideal) in terminal_charges(gs, ds, 1.).iter().zip(expected) {
                for (&v, ref_v) in actual.iter().zip(ideal) {
                    near(v, ref_v, 5e-16);
                }
            }
        }
    }

    #[test]
    fn swapping_physical_ends_preserves_charge_and_derivatives() {
        for (gs, ds) in [(1.2, 0.2), (1.2, 2.), (1.2, 0.), (0.3, -0.1), (-0.2, -1.)] {
            let [g, d] = terminal_charges(gs, ds, 2.3);
            let [gr, sr] = terminal_charges(gs - ds, -ds, 2.3);
            // The reversed call computes physical source charge in a
            // different voltage basis. Transform its Jacobian back.
            let restore = |[q, dg, dd]: [f64; 3]| [q, dg, -dg - dd];
            for i in 0..3 {
                near(g[i], restore(gr)[i], 2e-15);
                near(g[i] + d[i] + restore(sr)[i], 0., 2e-15);
            }
        }
    }

    #[test]
    fn jacobian_matches_charge_differences_including_reversal_and_pinch_off() {
        for ds in [-2., -0.001, -1e-12, 0., 1e-12, 0.25, 0.7, 1.] {
            for gs in [-0.2_f64, 0., 0.7, 1.] {
                if gs == 0. && ds >= 0. {
                    continue; // Non-differentiable off/on threshold.
                }
                let h = 1e-7 * gs.abs().max((gs - ds).abs());
                let rows = terminal_charges(gs, ds, 1.);
                for (col, dg, dd) in [(1, h, 0.), (2, 0., h)] {
                    let hi = terminal_charges(gs + dg, ds + dd, 1.);
                    let lo = terminal_charges(gs - dg, ds - dd, 1.);
                    for k in 0..2 {
                        near(rows[k][col], (hi[k][0] - lo[k][0]) / (2. * h), 2e-7);
                    }
                }
            }
        }
    }

    #[test]
    fn channel_charge_matches_direct_quadrature() {
        let steps = 4096;
        for (gs, ds) in [(1.5_f64, 0.5_f64), (1., -2.)] {
            let [g, d] = terminal_charges(gs, ds, 3.);
            let mut gate = 0.;
            let mut drain = 0.;
            for i in 0..steps {
                let x = (f64::from(i) + 0.5) / f64::from(steps);
                let u = ((1. - x) * gs.powi(2) + x * (gs - ds).powi(2)).sqrt();
                gate += 3. * u / f64::from(steps);
                drain -= 3. * x * u / f64::from(steps);
            }
            near(g[0], gate, 3e-8);
            near(d[0], drain, 3e-8);
        }
    }
}

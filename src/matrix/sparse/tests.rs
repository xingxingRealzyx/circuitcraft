use super::*;

fn labels(n: usize) -> Vec<String> {
    (0..n).map(|i| format!("V({i})")).collect()
}

#[test]
fn complex_permutations_preserve_unknown_order_across_row_scales() {
    // Deliberately leave the diagonal empty and vary row scales by 24 decades.
    // The largest coefficient on every row picks a distinct unknown.
    const N: usize = 101;
    let mut a = Sparse::new(N + 1);
    let mut x = vec![C::ZERO];
    x.extend((1..=N).map(|i| C::new((i as f64).sin(), (i as f64).cos())));
    for i in 1..=N {
        let scale = 10f64.powi((i % 25) as i32 - 12);
        for (offset, z) in [(3, C::new(4., -2.)), (18, C::I), (45, -C::ONE)] {
            let j = 1 + (i - 1 + offset) % N;
            a.add(i, j, z * scale);
            a.add(i, N + 1, z * scale * x[j]);
        }
    }
    let result = a.solve(&labels(N + 1), &Cache::default()).unwrap();
    for (got, expected) in result.iter().zip(x) {
        assert!((*got - expected).norm() < 1e-13);
    }
}

#[test]
fn reuse_requires_identical_coefficients_and_a_valid_residual() {
    let cache = Cache::default();
    let solve = |k: f64, rhs: f64| {
        let mut a = Sparse::new(2);
        a.add(1, 1, C::from(k));
        a.add(1, 2, C::from(rhs));
        a.solve(&labels(2), &cache)
    };
    assert_eq!(solve(2., 6.).unwrap()[1], C::from(3.));
    assert_eq!(solve(2., 8.).unwrap()[1], C::from(4.));
    // Corrupt a cached pivot. A different RHS must still check the original
    // equation, and identical sparsity with a different k must refactor.
    cache.0.borrow_mut().as_mut().unwrap().pivots[1].diagonal *= 2.;
    assert!(solve(2., 4.).unwrap_err().contains("residual at V(1)"));
    assert_eq!(solve(4., 4.).unwrap()[1], C::ONE);
    assert!(solve(0., 4.).unwrap_err().contains("unconstrained"));
    assert!(cache.0.borrow().is_none());
    assert!(solve(4., f64::INFINITY).unwrap_err().contains("non-finite"));
}

#[test]
fn initial_storage_fill_and_update_limits_fail_separately() {
    // All non-ground columns start with two entries. Pivoting on (1,1)
    // introduces the missing coefficient at (2,2).
    let rows = vec![
        Row::from([(0, C::ONE)]),
        Row::from([(1, C::from(4.)), (2, C::ONE)]),
        Row::from([(1, C::ONE), (3, C::from(4.))]),
        Row::from([(2, C::from(4.)), (3, C::ONE)]),
    ];
    let factor = |size, work| Factors::factor(rows.clone(), &labels(4), size, work);
    for (size, work, reason) in [(6, 10, "entry"), (7, 10, "fill"), (10, 0, "update")] {
        let error = factor(size, work).err().unwrap();
        assert!(error.contains(&format!("{reason} budget")), "{error}");
    }
    assert!(factor(8, 10).is_ok());
}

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
        Vec::from([(0, C::ONE)]),
        Vec::from([(1, C::from(4.)), (2, C::ONE)]),
        Vec::from([(1, C::ONE), (3, C::from(4.))]),
        Vec::from([(2, C::from(4.)), (3, C::ONE)]),
    ];
    let factor = |size, work| Factors::factor(rows.clone(), &labels(4), size, work);
    for (size, work, reason) in [(6, 10, "entry"), (7, 10, "fill"), (10, 0, "update")] {
        let error = factor(size, work).err().unwrap();
        assert!(error.contains(&format!("{reason} budget")), "{error}");
    }
    assert!(factor(8, 10).is_ok());
}

#[test]
fn equilibrating_steep_current_columns_preserves_units_and_rejects_rank_loss() {
    let matrix = |d: f64| {
        let mut a = Sparse::new(3);
        for (i, j, v) in [
            (1, 1, 1e16),
            (1, 2, 1.),
            (1, 3, 6.),
            (2, 1, 2e16),
            (2, 2, d),
            (2, 3, 4. + d * 4.),
        ] {
            a.add(i, j, C::from(v));
        }
        a
    };
    let names = labels(3);
    assert!(matrix(-1.).solve(&names, &Cache::default()).is_err());
    let x = matrix(-1.).equilibrate(&names).unwrap();
    assert!((x[1].re - 2e-16).abs() < 1e-28 && (x[2].re - 4.).abs() < 1e-12);
    assert!(matrix(2.).equilibrate(&names).is_none());
}

#[test]
fn long_rail_fast_path_then_cancellation_and_fill_preserve_column_order() {
    // Initial nonzeros in a long row. The first two corrections are in
    // place, the third cancels, and the fourth introduces new fill.
    let mut rows = vec![Vec::new(); 205];
    rows[4] = (2..201).map(|j| (j, C::from(j as f64))).collect();
    let upper = vec![(2, C::I), (3, C::ONE), (6, C::from(6.)), (202, C::I)];
    rows[1] = upper.clone();
    let mut work = Elimination {
        columns: Columns::new(&rows),
        remaining: 1,
        scratch: Vec::new(),
    };
    let mut target: VecDeque<_> = rows[4].iter().copied().collect();
    work.columns.begin_pivot(&upper, 1);
    work.merge(&mut target, 4, &upper, C::ONE, "rail").unwrap();
    work.columns.end_pivot(&upper);
    assert_eq!(work.remaining, 0);
    rows[1].clear();
    let mut expected_row: BTreeMap<_, _> = rows[4].iter().copied().collect();
    for (j, z) in upper {
        let value = expected_row.entry(j).or_default();
        *value -= z;
        if *value == C::ZERO {
            expected_row.remove(&j);
        }
    }
    rows[4] = expected_row.into_iter().collect();
    assert_eq!(target, rows[4]);
    let mut expected = Columns::new(&rows);
    assert_eq!(work.columns.rows, expected.rows);
    while let Some(next) = expected.pop() {
        assert_eq!(work.columns.pop(), Some(next));
    }
    assert!(work.columns.pop().is_none());
}

#[test]
fn current_driven_star_keeps_the_shared_row_live_until_the_last_leaf() {
    const N: usize = 1500;
    let mut matrix = Sparse::new(N + 2);
    for j in 2..N + 2 {
        matrix.add(1, 1, C::ONE);
        matrix.add(1, j, -C::ONE);
        matrix.add(j, 1, -C::ONE);
        matrix.add(j, j, C::from(2.));
    }
    matrix.add(1, N + 2, C::from(N as f64));
    let x = matrix.solve(&labels(N + 2), &Cache::default()).unwrap();
    assert!((x[1] - C::from(2.)).norm() < 1e-10);
    assert!(x[2..].iter().all(|v| (*v - C::ONE).norm() < 1e-10));
}

#[test]
fn indexed_degrees_match_ordered_set_after_updates_and_pops() {
    let n = 513;
    let mut degree = DegreeIndex::new(&vec![Column::default(); n]);
    let mut reference = (0..n).map(|j| (0, j)).collect::<BTreeSet<_>>();
    let mut active = vec![Some(0); n];
    let mut seed = 17u32;
    let mut next = || {
        seed = seed.wrapping_mul(1664525).wrapping_add(1013904223);
        seed as usize
    };
    for _ in 0..n {
        for _ in 0..24 {
            let j = next() % n;
            if let Some(old) = active[j] {
                let value = next() % 39;
                reference.remove(&(old, j));
                reference.insert((value, j));
                degree.update(j, value);
                active[j] = Some(value);
            }
        }
        let (_, j) = reference.pop_first().unwrap();
        active[j] = None;
        assert_eq!(degree.pop(), Some(j));
    }
    assert!(degree.pop().is_none());
}

#[test]
fn real_and_complex_entries_round_trip_last_index_and_signed_zeros() {
    let last = super::super::MAX_UNKNOWNS - 1;
    for complex in [false, true] {
        let mut store = Coefficients::new(0, complex);
        for (i, z) in [
            (last, C::new(-0., -0.)),
            (0, C::new(3., 0.)),
            (last, if complex { C::I } else { C::ONE }),
        ] {
            let k = store.offset();
            store.push(i, z);
            let (j, value) = store.get(k);
            assert_eq!(i, j);
            assert_eq!(value.re.to_bits(), z.re.to_bits());
            assert_eq!(value.im.to_bits(), z.im.to_bits());
        }
    }
}

#[test]
fn assembly_and_transpose_keep_long_sorted_rails_and_exact_cancellation() {
    let mut row = Row::default();
    let mut column = Column::default();
    for i in (0..360).rev() {
        column.insert(i);
        row.add(i, C::ONE);
    }
    assert!(matches!(row, Row::Rail(_)));
    assert!(matches!(column, Column::Tree(_)));
    for i in (0..360).step_by(2) {
        column.remove(i);
        row.add(i, -C::ONE);
    }
    assert_eq!(row.defect(C::from(180.), &vec![C::ONE; 360]), C::ZERO);
    let sorted = row.into_sorted();
    assert_eq!(sorted.len(), 180);
    assert!(
        sorted
            .iter()
            .enumerate()
            .all(|(i, &e)| e == (2 * i + 1, C::ONE))
    );
    assert_eq!(column.into_rows(), (1..360).step_by(2).collect::<Vec<_>>());
}

#[test]
fn maximum_entry_and_update_budgets_preserve_old_limits() {
    assert_eq!(budgets(1), (524288, 32000000));
    assert_eq!(budgets(8192), (524288, 32000000));
    assert_eq!(budgets(8193), (524352, 32003906));
    assert_eq!(budgets(32768), (2097152, 128000000));
    assert_eq!(budgets(usize::MAX), budgets(32768));
}

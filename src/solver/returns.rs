//! KCL rows in a floating island sum to zero, even if other equations sense
//! the island's voltage. Detect this exact dependency before roundoff in a
//! long elimination chain can turn it into an apparently usable pivot.
use crate::circuit::{Circuit, Kind};

struct Components(Vec<usize>);

impl Components {
    fn root(&mut self, mut i: usize) -> usize {
        while self.0[i] != i {
            self.0[i] = self.0[self.0[i]];
            i = self.0[i];
        }
        i
    }

    fn connect(&mut self, p: usize, n: usize) {
        let (p, n) = (self.root(p), self.root(n));
        self.0[p.max(n)] = p.min(n);
    }
}

/// Every analysis starts at a DC solution except AC on a purely linear
/// circuit. Count only possible current return ports, never sensing inputs.
/// This is necessary, not sufficient: rank and residual checks still follow.
pub(super) fn validate(circuit: &Circuit, linear_ac: bool) -> Result<(), String> {
    let mut islands = Components((0..circuit.nodes.len()).collect());
    for e in &circuit.elements {
        match e.kind {
            Kind::T { p2, n2, .. } => islands.connect(p2, n2),
            Kind::I(_) => continue,
            Kind::C(_) if !linear_ac => continue,
            Kind::Q { base, .. } => islands.connect(base, e.n),
            _ => {}
        }
        islands.connect(e.p, e.n);
    }
    for (i, name) in circuit.nodes.iter().enumerate().skip(1) {
        if islands.root(i) != 0 {
            return Err(format!(
                "singular system: floating network at V({name}); check the {} return path to ground",
                if linear_ac { "AC" } else { "DC" }
            ));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use crate::{Backend, solve, solve_with_backend};
    use std::fmt::Write;

    #[test]
    fn roundoff_cannot_ground_a_large_floating_island() {
        let mut circuit = String::from("balanced island\nV1 bus 0 1\nI1 bus hub 0\n");
        for i in 0..4000 {
            writeln!(circuit, "R{i} hub t{i} 1k").unwrap();
        }
        circuit.push_str(".op\n.end");
        let err = solve(&circuit).unwrap_err();
        assert!(err.contains("floating network at V(hub)"), "{err}");
    }

    #[test]
    fn controlled_source_input_and_dc_capacitor_do_not_give_a_return_path() {
        let net = "sense\nV1 rail 0 AC 1\nR1 rail out 1k\nE1 out 0 sense 0 2\nC1 sense rail 1p\n";
        for backend in [Backend::Dense, Backend::Sparse] {
            let err = solve_with_backend(&format!("{net}.op\n.end"), backend).unwrap_err();
            assert!(err.contains("V(sense)"), "{err}");
            solve_with_backend(&format!("{net}.ac lin 1 1k 1k\n.end"), backend).unwrap();
        }
    }
}

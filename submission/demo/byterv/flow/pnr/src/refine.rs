use crate::netlist::{CellId, Control, NetId, Netlist};
use crate::place::Rng;
use crate::route::Router;
use crate::sites::*;
use std::time::Instant;

struct Board<'a> {
    netlist: &'a Netlist,
    cell_at: Vec<Option<CellId>>,
    fixed: Vec<bool>,
    reset_tiles: Vec<bool>,
}

fn control_net(control: Control) -> Option<NetId> {
    match control {
        Control::Net(net) => Some(net),
        _ => None,
    }
}

impl Board<'_> {
    fn legal(&self, moves: &[(CellId, SiteId)]) -> bool {
        moves.iter().all(|(cell, site)| {
            let Some(logic) = self.netlist.logic(*cell) else { return true };
            let first = site / SLOTS * SLOTS;
            if logic.reset == Control::Net(self.netlist.reset) && !self.reset_tiles[first / SLOTS] {
                return false;
            }
            (first..first + SLOTS).all(|slot| {
                let occupant = match moves.iter().find(|(_, target)| *target == slot) {
                    Some((other, _)) => Some(*other),
                    None => self.cell_at[slot].filter(|other| !moves.iter().any(|(moved, _)| moved == other)),
                };
                let Some(other) = occupant.and_then(|c| self.netlist.logic(c)) else { return true };
                let agree = |a: Control, b: Control| match (control_net(a), control_net(b)) {
                    (Some(a), Some(b)) => a == b,
                    _ => true,
                };
                agree(logic.enable, other.enable) && agree(logic.reset, other.reset)
            })
        })
    }

    fn swap(&self, router: &Router, cell: CellId, site: SiteId) -> Option<Vec<(CellId, SiteId)>> {
        let from = router.site_of[cell];
        match self.cell_at[site] {
            Some(other) if self.fixed[other] => None,
            Some(other) => Some(vec![(cell, site), (other, from)]),
            None => Some(vec![(cell, site)]),
        }
    }
}

fn note(router: &mut Router, period: u32, best: &mut u32, target: &mut i64, cost: &mut f64) {
    if period < *best {
        *best = period;
        *target = *best as i64 * 94 / 100;
        *cost = router.excess(*target);
        router.checkpoint();
    }
}

pub fn refine(router: &mut Router, netlist: &Netlist, sites: &Sites, seed: u64, seconds: f64, label: usize) -> u32 {
    let mut rng = Rng::new(seed ^ 0x5eed);
    let mut board = Board {
        netlist,
        cell_at: vec![None; sites.len()],
        fixed: vec![false; netlist.cells.len()],
        reset_tiles: vec![false; sites.logic_sites / SLOTS],
    };
    for (cell, site) in router.site_of.iter().enumerate() {
        board.cell_at[*site] = Some(cell);
        if netlist.logic(cell).is_some_and(|l| l.reset == Control::Net(netlist.reset)) {
            board.reset_tiles[site / SLOTS] = true;
        }
    }
    for cell in netlist.chains.iter().flatten() {
        board.fixed[*cell] = true;
    }
    let start = Instant::now();
    let mut report = router.analyse(0);
    let mut best = report.period;
    let first = best;
    let mut target = best as i64 * 94 / 100;
    let mut cost = router.excess(target);
    let (mut tried, mut kept) = (0u64, 0u64);
    let mut stale = 0;
    let mut last_log = 0.0;
    loop {
        let elapsed = start.elapsed().as_secs_f64();
        if elapsed > seconds {
            break;
        }
        if elapsed - last_log > 30.0 {
            last_log = elapsed;
            eprintln!("  refine {label}: {elapsed:.0} s, {best} ps, {kept} of {tried} moves, cost {cost:.0}");
        }
        let progress = elapsed / seconds;
        let slackness = 1.0 + 0.04 * (1.0 - progress) * rng.unit() * rng.unit();
        let threshold = 1.0 - 0.35 * rng.unit() as f32 * rng.unit() as f32 - 0.02;
        if rng.below(4) == 0 {
            let detours = router.detours(&report.criticality, threshold);
            if !detours.is_empty() {
                let conn = detours[rng.below(detours.len())];
                tried += 1;
                if let Some(new) = router.attempt(&[], &[conn], &report.criticality, target, cost * slackness) {
                    kept += 1;
                    cost = new;
                    report = router.analyse(0);
                    note(router, report.period, &mut best, &mut target, &mut cost);
                }
                continue;
            }
        }
        let hot: Vec<CellId> = (0..netlist.cells.len())
            .filter(|cell| {
                !board.fixed[*cell]
                    && (router.input_criticality(*cell, &report.criticality) > threshold
                        || router.output_criticality(*cell, &report.criticality) > threshold)
            })
            .collect();
        if hot.is_empty() {
            stale += 1;
            assert!(stale < 100_000, "no movable cell is critical");
            continue;
        }
        let cell = hot[rng.below(hot.len())];
        let from = router.site_of[cell];
        let kind = sites.kind(from);
        let reach = [1, 1, 2, 3, 12][rng.below(5)];
        let candidates: Vec<SiteId> = (0..sites.len())
            .filter(|site| {
                let (here, there) = (sites.tiles[from], sites.tiles[*site]);
                *site != from
                    && sites.kind(*site) == kind
                    && (kind != SiteKind::Logic || (here.x.abs_diff(there.x) <= reach && here.y.abs_diff(there.y) <= reach))
            })
            .collect();
        let site = candidates[rng.below(candidates.len())];
        let Some(moves) = board.swap(router, cell, site).filter(|moves| board.legal(moves)) else { continue };
        tried += 1;
        let old: Vec<SiteId> = moves.iter().map(|(cell, _)| router.site_of[*cell]).collect();
        if let Some(new) = router.attempt(&moves, &[], &report.criticality, target, cost * slackness) {
            kept += 1;
            cost = new;
            for site in &old {
                board.cell_at[*site] = None;
            }
            for (cell, site) in &moves {
                board.cell_at[*site] = Some(*cell);
            }
            report = router.analyse(0);
            note(router, report.period, &mut best, &mut target, &mut cost);
        }
    }
    router.restore();
    eprintln!("  refine {label}: {first} ps to {best} ps, {kept} of {tried} moves, clocks {:?} expanded {}", router.clocks, router.expanded);
    best
}

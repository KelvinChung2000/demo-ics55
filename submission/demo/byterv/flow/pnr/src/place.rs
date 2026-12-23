use crate::fast::FastTiming;
use crate::netlist::{CellId, Control, Kind, NetId, Netlist};
use crate::sites::*;
use crate::timing::{ConnDelay, Pins, TimingGraph};

pub struct Rng(u64);

impl Rng {
    pub fn new(seed: u64) -> Rng {
        Rng(seed.wrapping_mul(0x9e37_79b9_7f4a_7c15) ^ 0x5851_f42d_4c95_7f2d)
    }
    fn next(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0.wrapping_mul(0x2545_f491_4f6c_dd1d)
    }
    pub fn below(&mut self, n: usize) -> usize {
        ((self.next() >> 32) as usize * n) >> 32
    }
    pub fn unit(&mut self) -> f64 {
        (self.next() >> 11) as f64 / (1u64 << 53) as f64
    }
}

#[derive(Clone, Copy)]
pub struct Options {
    pub seed: u64,
    pub effort: f64,
    pub sharpness: f32,
    pub wire_weight: f64,
    pub momentum: f64,
    pub growth: f64,
    pub heat: f64,
}

struct ConnInfo {
    driver: CellId,
    pin: u8,
    sink: CellId,
    base: usize,
    stride: usize,
}

pub struct Placer<'a> {
    netlist: &'a Netlist,
    sites: &'a Sites,
    graph: &'a TimingGraph,
    options: Options,
    rng: Rng,
    pub site_of: Vec<SiteId>,
    cell_at: Vec<Option<CellId>>,
    chain_of: Vec<Option<usize>>,
    conns: Vec<Option<ConnInfo>>,
    cell_conns: Vec<Vec<usize>>,
    cell_nets: Vec<Vec<NetId>>,
    net_cells: Vec<Vec<CellId>>,
    weight: Vec<f64>,
    conn_cost: Vec<f64>,
    net_cost: Vec<f64>,
    enable: Vec<Option<NetId>>,
    reset: Vec<Option<NetId>>,
    control_weight: f64,
    mark_conn: Vec<u32>,
    mark_net: Vec<u32>,
    stamp: u32,
}

const WIDE_NET: usize = 48;

impl<'a> Placer<'a> {
    pub fn new(netlist: &'a Netlist, sites: &'a Sites, graph: &'a TimingGraph, options: Options) -> Placer<'a> {
        let cells = netlist.cells.len();
        let mut conns = Vec::new();
        let mut cell_conns = vec![Vec::new(); cells];
        for (id, conn) in graph.connections.iter().enumerate() {
            let net = &netlist.nets[conn.net];
            let sink = net.sinks[conn.sink];
            conns.push(net.driver.map(|(driver, pin)| {
                let (base, stride) = sites.target_base(netlist, sink);
                cell_conns[driver].push(id);
                if driver != sink.cell {
                    cell_conns[sink.cell].push(id);
                }
                ConnInfo { driver, pin, sink: sink.cell, base, stride }
            }));
        }
        let mut net_cells = Vec::new();
        let mut cell_nets = vec![Vec::new(); cells];
        for (id, net) in netlist.nets.iter().enumerate() {
            let mut members: Vec<CellId> = net.sinks.iter().map(|s| s.cell).chain(net.driver.map(|d| d.0)).collect();
            members.sort_unstable();
            members.dedup();
            if net.driver.is_none() || members.len() > WIDE_NET {
                members.clear();
            }
            for cell in &members {
                cell_nets[*cell].push(id);
            }
            net_cells.push(members);
        }
        let control = |pick: fn(&crate::netlist::Logic) -> Control| -> Vec<Option<NetId>> {
            (0..cells)
                .map(|cell| match netlist.logic(cell).map(pick) {
                    Some(Control::Net(net)) => Some(net),
                    _ => None,
                })
                .collect()
        };
        let mut chain_of = vec![None; cells];
        for (id, chain) in netlist.chains.iter().enumerate() {
            for cell in chain {
                chain_of[*cell] = Some(id);
            }
        }
        let mut placer = Placer {
            netlist,
            sites,
            graph,
            options,
            rng: Rng::new(options.seed),
            site_of: vec![usize::MAX; cells],
            cell_at: vec![None; sites.len()],
            chain_of,
            weight: vec![1.0; conns.len()],
            conn_cost: vec![0.0; conns.len()],
            net_cost: vec![0.0; netlist.nets.len()],
            enable: control(|l| l.enable),
            reset: control(|l| l.reset),
            control_weight: 3000.0,
            mark_conn: vec![0; conns.len()],
            mark_net: vec![0; netlist.nets.len()],
            stamp: 0,
            conns,
            cell_conns,
            cell_nets,
            net_cells,
        };
        placer.initial();
        placer
    }

    fn put(&mut self, cell: CellId, site: SiteId) {
        self.site_of[cell] = site;
        self.cell_at[site] = Some(cell);
    }

    fn column_site(&self, column: usize, index: usize) -> SiteId {
        let rows = self.sites.logic_sites / SLOTS / self.sites.columns.len();
        let tile = crate::fabric::Tile { x: self.sites.columns[column], y: (rows - index / SLOTS) as u8 };
        self.sites.logic_site(tile, index % SLOTS).expect("logic column site")
    }

    fn initial(&mut self) {
        let height = self.sites.logic_sites / self.sites.columns.len();
        let mut fill = vec![0; self.sites.columns.len()];
        for (id, chain) in self.netlist.chains.iter().enumerate() {
            let column = (id * 2 + self.rng.below(2)) % fill.len();
            assert!(fill[column] + chain.len() <= height, "chains overflow a column");
            for cell in chain {
                let site = self.column_site(column, fill[column]);
                self.put(*cell, site);
                fill[column] += 1;
            }
        }
        for kind in [SiteKind::Logic, SiteKind::Macc, SiteKind::Pad, SiteKind::Buffer] {
            let mut free: Vec<SiteId> =
                (0..self.sites.len()).filter(|s| self.sites.kind(*s) == kind && self.cell_at[*s].is_none()).collect();
            for i in (1..free.len()).rev() {
                let j = self.rng.below(i + 1);
                free.swap(i, j);
            }
            for cell in 0..self.netlist.cells.len() {
                let matches = matches!(
                    (&self.netlist.cells[cell].kind, kind),
                    (Kind::Logic(_), SiteKind::Logic) | (Kind::Macc(_), SiteKind::Macc) | (Kind::Pad(_), SiteKind::Pad) | (Kind::Buffer(_), SiteKind::Buffer)
                );
                if matches && self.site_of[cell] == usize::MAX {
                    let site = free.pop().unwrap_or_else(|| panic!("more {kind:?} cells than sites"));
                    self.put(cell, site);
                }
            }
        }
    }

    fn conn_estimate(&self, id: usize) -> u16 {
        let Some(info) = &self.conns[id] else { return 0 };
        let target = info.base.wrapping_add(info.stride.wrapping_mul(self.site_of[info.sink]));
        self.sites.estimate(target, self.sites.source_index(self.site_of[info.driver], info.pin))
    }

    fn wire_cost(&self, net: NetId) -> f64 {
        let members = &self.net_cells[net];
        if members.len() < 2 {
            return 0.0;
        }
        let (mut x0, mut x1, mut y0, mut y1) = (u8::MAX, 0, u8::MAX, 0);
        for cell in members {
            let tile = self.sites.tiles[self.site_of[*cell]];
            x0 = x0.min(tile.x);
            x1 = x1.max(tile.x);
            y0 = y0.min(tile.y);
            y1 = y1.max(tile.y);
        }
        let spread = 1.0 + (members.len() as f64 - 3.0).max(0.0) * 0.045;
        ((x1 - x0) as f64 + (y1 - y0) as f64) * spread * self.options.wire_weight
    }

    fn control_cost(&self, tile_first: SiteId) -> f64 {
        let mut conflicts = 0;
        for table in [&self.enable, &self.reset] {
            let mut seen = [usize::MAX; SLOTS];
            let mut count = 0;
            for slot in 0..SLOTS {
                if let Some(net) = self.cell_at[tile_first + slot].and_then(|cell| table[cell]) {
                    if !seen[..count].contains(&net) {
                        seen[count] = net;
                        count += 1;
                    }
                }
            }
            conflicts += count.saturating_sub(1);
        }
        conflicts as f64 * self.control_weight
    }

    pub fn delays(&self) -> Vec<ConnDelay> {
        (0..self.conns.len())
            .map(|id| {
                let to_out = self.conn_estimate(id) as u32;
                let gain = self.conns[id].as_ref().map_or(0, |info| self.sites.carry_gain[self.site_of[info.sink]]);
                ConnDelay { to_out, to_carry: to_out.saturating_sub(gain) }
            })
            .collect()
    }

    fn refresh(&mut self) -> u32 {
        let delays = self.delays();
        let report = self.graph.analyse(self.netlist, self.sites, &self.site_of, &delays, Pins::Estimated, 0);
        for (id, crit) in report.criticality.iter().enumerate() {
            let fresh = crit.powf(self.options.sharpness) as f64;
            self.weight[id] = match self.options.momentum {
                0.0 => 0.02 + fresh,
                rate => (self.weight[id] * (1.0 - 0.2 * rate + rate * fresh)).clamp(0.02, 5.0),
            };
        }
        for id in 0..self.conns.len() {
            self.conn_cost[id] = self.weight[id] * delays[id].to_out as f64;
        }
        for net in 0..self.net_cells.len() {
            self.net_cost[net] = self.wire_cost(net);
        }
        report.period
    }

    fn try_moves(&mut self, moves: &[(CellId, SiteId)], temperature: f64) -> (bool, f64) {
        self.stamp += 1;
        let mut conns: Vec<usize> = Vec::with_capacity(32);
        let mut nets: Vec<NetId> = Vec::with_capacity(16);
        let mut tiles: Vec<SiteId> = Vec::with_capacity(8);
        for &(cell, target) in moves {
            for &conn in &self.cell_conns[cell] {
                if self.mark_conn[conn] != self.stamp {
                    self.mark_conn[conn] = self.stamp;
                    conns.push(conn);
                }
            }
            for &net in &self.cell_nets[cell] {
                if self.mark_net[net] != self.stamp {
                    self.mark_net[net] = self.stamp;
                    nets.push(net);
                }
            }
            for site in [self.site_of[cell], target] {
                if site < self.sites.logic_sites {
                    let first = site / SLOTS * SLOTS;
                    if !tiles.contains(&first) {
                        tiles.push(first);
                    }
                }
            }
        }
        let before: f64 = tiles.iter().map(|t| self.control_cost(*t)).sum();
        let old: Vec<(CellId, SiteId)> = moves.iter().map(|(cell, _)| (*cell, self.site_of[*cell])).collect();
        for (cell, _) in moves {
            self.cell_at[self.site_of[*cell]] = None;
        }
        for (cell, site) in moves {
            self.put(*cell, *site);
        }
        let mut delta = tiles.iter().map(|t| self.control_cost(*t)).sum::<f64>() - before;
        let new_conn: Vec<f64> = conns.iter().map(|id| self.weight[*id] * self.conn_estimate(*id) as f64).collect();
        let new_net: Vec<f64> = nets.iter().map(|net| self.wire_cost(*net)).collect();
        delta += conns.iter().zip(&new_conn).map(|(id, cost)| cost - self.conn_cost[*id]).sum::<f64>();
        delta += nets.iter().zip(&new_net).map(|(net, cost)| cost - self.net_cost[*net]).sum::<f64>();
        if delta <= 0.0 || (temperature > 0.0 && self.rng.unit() < (-delta / temperature).exp()) {
            for (id, cost) in conns.iter().zip(new_conn) {
                self.conn_cost[*id] = cost;
            }
            for (net, cost) in nets.iter().zip(new_net) {
                self.net_cost[*net] = cost;
            }
            (true, delta)
        } else {
            for (cell, _) in moves {
                self.cell_at[self.site_of[*cell]] = None;
            }
            for (cell, site) in old {
                self.put(cell, site);
            }
            (false, delta)
        }
    }

    fn chain_moves(&mut self, chain: usize) -> Option<Vec<(CellId, SiteId)>> {
        let members = &self.netlist.chains[chain];
        let height = self.sites.logic_sites / self.sites.columns.len();
        let column = self.rng.below(self.sites.columns.len());
        let start = self.rng.below(height - members.len() + 1);
        let targets: Vec<SiteId> = (0..members.len()).map(|k| self.column_site(column, start + k)).collect();
        let vacated: Vec<SiteId> = members.iter().map(|c| self.site_of[*c]).filter(|s| !targets.contains(s)).collect();
        let mut moves: Vec<(CellId, SiteId)> = members.iter().copied().zip(targets.iter().copied()).collect();
        let mut spare = vacated.into_iter();
        for site in &targets {
            match self.cell_at[*site] {
                Some(cell) if self.chain_of[cell] == Some(chain) => {}
                Some(cell) if self.chain_of[cell].is_some() => return None,
                Some(cell) => moves.push((cell, spare.next()?)),
                None => {
                    spare.next();
                }
            }
        }
        Some(moves)
    }

    fn propose(&mut self, window: f64) -> Option<Vec<(CellId, SiteId)>> {
        self.propose_from(None, window)
    }

    fn propose_from(&mut self, chosen: Option<CellId>, window: f64) -> Option<Vec<(CellId, SiteId)>> {
        let cell = chosen.unwrap_or_else(|| self.rng.below(self.netlist.cells.len()));
        if let Some(chain) = self.chain_of[cell] {
            return if self.rng.below(6) == 0 { self.chain_moves(chain) } else { None };
        }
        let from = self.site_of[cell];
        let (first, count) = match self.sites.kind(from) {
            SiteKind::Logic => (0, self.sites.logic_sites),
            SiteKind::Macc => (self.sites.logic_sites, self.sites.macc_sites),
            SiteKind::Pad => (self.sites.logic_sites + self.sites.macc_sites, self.sites.pad_sites),
            SiteKind::Buffer => (self.sites.logic_sites + self.sites.macc_sites + self.sites.pad_sites, BUFFERS.len()),
        };
        let here = self.sites.tiles[from];
        for _ in 0..40 {
            let site = first + self.rng.below(count);
            let there = self.sites.tiles[site];
            let near = first > 0
                || (here.x.abs_diff(there.x) as f64 <= window && here.y.abs_diff(there.y) as f64 <= window);
            if site == from || !near {
                continue;
            }
            return match self.cell_at[site] {
                Some(other) if self.chain_of[other].is_some() => None,
                Some(other) => Some(vec![(cell, site), (other, from)]),
                None => Some(vec![(cell, site)]),
            };
        }
        None
    }

    pub fn resume(&mut self, path: &std::path::Path) -> u32 {
        let text = std::fs::read_to_string(path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
        let names: std::collections::HashMap<&str, CellId> = self.netlist.cells.iter().enumerate().map(|(id, c)| (c.name.as_str(), id)).collect();
        let mut wanted: Vec<Option<SiteId>> = vec![None; self.netlist.cells.len()];
        for line in text.lines() {
            let (place, name) = line.split_once(' ').expect("placement line");
            let (tile, slot) = place.split_once('.').expect("site name");
            let tile = crate::fabric::Tile::parse(tile);
            let slot = LETTERS.iter().position(|l| slot.starts_with(*l)).expect("slot letter");
            let Some(&cell) = names.get(name) else { continue };
            let site = match self.netlist.cells[cell].kind {
                Kind::Logic(_) => self.sites.logic_site(tile, slot).expect("logic site"),
                _ => {
                    let here: Vec<SiteId> = (self.sites.logic_sites..self.sites.len()).filter(|s| self.sites.tiles[*s] == tile).collect();
                    *here.iter().find(|s| self.sites.letter(**s) == LETTERS[slot]).expect("block site")
                }
            };
            wanted[cell] = Some(site);
        }
        self.cell_at.iter_mut().for_each(|c| *c = None);
        let missing: Vec<CellId> = (0..wanted.len()).filter(|c| wanted[*c].is_none()).collect();
        for (cell, site) in wanted.into_iter().enumerate() {
            if let Some(site) = site {
                self.put(cell, site);
            }
        }
        for cell in missing {
            let kind = match self.netlist.cells[cell].kind {
                Kind::Logic(_) => SiteKind::Logic,
                Kind::Macc(_) => SiteKind::Macc,
                Kind::Pad(_) => SiteKind::Pad,
                Kind::Buffer(_) => SiteKind::Buffer,
            };
            let free: Vec<SiteId> =
                (0..self.sites.len()).filter(|s| self.sites.kind(*s) == kind && self.cell_at[*s].is_none()).collect();
            let site = free
                .into_iter()
                .find(|s| {
                    self.put(cell, *s);
                    let legal = kind != SiteKind::Logic || self.control_cost(*s / SLOTS * SLOTS) == 0.0;
                    self.cell_at[*s] = None;
                    legal
                })
                .expect("a free legal site");
            self.put(cell, site);
        }
        self.refresh()
    }

    pub fn conflicts(&self) -> f64 {
        (0..self.sites.logic_sites / SLOTS).map(|t| self.control_cost(t * SLOTS)).sum::<f64>() / self.control_weight
    }

    pub fn run(&mut self) -> u32 {
        self.refresh();
        let batch = (self.options.effort * (self.netlist.cells.len() as f64).powf(4.0 / 3.0)) as usize;
        let mut sum = 0.0;
        let mut square = 0.0;
        for _ in 0..self.netlist.cells.len() {
            if let Some(moves) = self.propose(20.0) {
                let (_, delta) = self.try_moves(&moves, f64::INFINITY);
                sum += delta;
                square += delta * delta;
            }
        }
        let n = self.netlist.cells.len() as f64;
        let mut temperature = 5.0 * (square / n - (sum / n).powi(2)).max(1.0).sqrt();
        let mut window = 12.0;
        let mut period;
        loop {
            period = self.refresh();
            let (mut accepted, mut tried) = (0usize, 0usize);
            for step in 0..batch {
                if step % (batch / 4 + 1) == batch / 4 {
                    self.refresh();
                }
                if let Some(moves) = self.propose(window) {
                    tried += 1;
                    accepted += self.try_moves(&moves, temperature).0 as usize;
                }
            }
            let rate = accepted as f64 / tried.max(1) as f64;
            temperature *= match rate {
                r if r > 0.96 => 0.5,
                r if r > 0.8 => 0.9,
                r if r > 0.15 => 0.95,
                _ => 0.85,
            };
            window = (window * (1.0 - 0.44 + rate)).clamp(1.0, 12.0);
            self.control_weight = (self.control_weight * 1.02).min(60000.0);
            if rate < 0.01 || temperature < 0.05 {
                break;
            }
        }
        self.control_weight = 1e6;
        for round in 0..12 {
            period = self.refresh();
            for _ in 0..batch {
                if let Some(moves) = self.propose(if round < 4 { 12.0 } else { 2.0 }) {
                    self.try_moves(&moves, 0.0);
                }
            }
        }
        period = period.min(self.refresh());
        period
    }

    fn exact(&mut self, fast: &mut FastTiming, target: i32) -> (f64, i32) {
        for id in 0..self.conns.len() {
            fast.delay[id] = self.conn_estimate(id) as i32;
        }
        fast.excess(self.sites, &self.site_of, target)
    }

    pub fn settle(&mut self, steps: usize, margin: f64) -> u32 {
        let mut fast = FastTiming::build(self.netlist, self.sites, self.graph);
        let (_, mut worst) = self.exact(&mut fast, 9000);
        let mut target = (worst as f64 * margin) as i32;
        let (mut cost, _) = self.exact(&mut fast, target);
        let mut wire: f64 = (0..self.net_cells.len()).map(|net| self.wire_cost(net)).sum();
        let budget = wire * self.options.growth;
        let mut best = (worst, self.site_of.clone());
        let mut hot: Vec<CellId> = Vec::new();
        let mut touched: Vec<usize> = Vec::new();
        for step in 0..steps {
            if step % 4000 == 0 {
                let delays = self.delays();
                let report = self.graph.analyse(self.netlist, self.sites, &self.site_of, &delays, Pins::Estimated, 0);
                hot.clear();
                for (id, crit) in report.criticality.iter().enumerate() {
                    if let (true, Some(info)) = (*crit > 0.88, &self.conns[id]) {
                        hot.extend([info.driver, info.sink]);
                    }
                }
            }
            let heat = 1.0 - step as f64 / steps as f64;
            let window = [1.0, 2.0, 3.0, 12.0][self.rng.below(4)];
            let chosen = (self.rng.below(4) != 0 && !hot.is_empty()).then(|| hot[self.rng.below(hot.len())]);
            let Some(moves) = self.propose_from(chosen, window) else { continue };
            let mut tiles: Vec<SiteId> = Vec::with_capacity(4);
            for site in moves.iter().flat_map(|(cell, target)| [self.site_of[*cell], *target]) {
                if site < self.sites.logic_sites && !tiles.contains(&(site / SLOTS * SLOTS)) {
                    tiles.push(site / SLOTS * SLOTS);
                }
            }
            let old: Vec<(CellId, SiteId)> = moves.iter().map(|(cell, _)| (*cell, self.site_of[*cell])).collect();
            self.stamp += 1;
            let mut nets: Vec<NetId> = Vec::with_capacity(16);
            for (cell, _) in &moves {
                for &net in &self.cell_nets[*cell] {
                    if self.mark_net[net] != self.stamp {
                        self.mark_net[net] = self.stamp;
                        nets.push(net);
                    }
                }
            }
            let wire_before: f64 = nets.iter().map(|net| self.wire_cost(*net)).sum();
            for (cell, _) in &moves {
                self.cell_at[self.site_of[*cell]] = None;
            }
            for (cell, site) in &moves {
                self.put(*cell, *site);
            }
            let legal = tiles.iter().all(|tile| self.control_cost(*tile) == 0.0);
            let mut accepted = false;
            touched.clear();
            if legal {
                for (cell, _) in &moves {
                    touched.extend(&self.cell_conns[*cell]);
                }
                for &id in &touched {
                    fast.delay[id] = self.conn_estimate(id) as i32;
                }
                let (new, worst_now) = fast.excess(self.sites, &self.site_of, target);
                let wire_after: f64 = nets.iter().map(|net| self.wire_cost(*net)).sum();
                let wire_new = wire + wire_after - wire_before;
                let ratio = 1.0 + self.options.heat * heat * self.rng.unit() * self.rng.unit();
                accepted = new + 0.02 * wire_new <= (cost + 0.02 * wire) * ratio && wire_new <= budget.max(wire);
                if accepted {
                    (cost, wire) = (new, wire_new);
                    if worst_now < worst {
                        worst = worst_now;
                    }
                    if worst_now < best.0 {
                        best = (worst_now, self.site_of.clone());
                        target = (worst_now as f64 * margin) as i32;
                        cost = fast.excess(self.sites, &self.site_of, target).0;
                    }
                }
            }
            if !accepted {
                for (cell, _) in &moves {
                    self.cell_at[self.site_of[*cell]] = None;
                }
                for (cell, site) in old {
                    self.put(cell, site);
                }
                for &id in &touched {
                    fast.delay[id] = self.conn_estimate(id) as i32;
                }
            }
        }
        for site in &mut self.cell_at {
            *site = None;
        }
        for (cell, site) in best.1.into_iter().enumerate() {
            self.put(cell, site);
        }
        self.refresh()
    }
}

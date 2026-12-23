use crate::fabric::{Fabric, WireId, UNREACHED};
use crate::netlist::{Kind, Netlist, Port};
use crate::sites::*;
use crate::timing::{ConnDelay, Pins, Report, TimingGraph};
use std::cmp::Reverse;
use std::collections::{BinaryHeap, HashMap, HashSet};

#[derive(Clone, Copy)]
struct Hop {
    wire: WireId,
    from: WireId,
    pip: u32,
    delay: u16,
}

#[derive(Clone, Default)]
struct Route {
    hops: Vec<Hop>,
}

pub struct Router<'a> {
    fabric: &'a Fabric,
    netlist: &'a Netlist,
    sites: &'a Sites,
    graph: &'a TimingGraph,
    pub site_of: Vec<SiteId>,
    occupancy: Vec<u16>,
    history: Vec<f32>,
    routes: Vec<Route>,
    pub delay: Vec<ConnDelay>,
    pub pin_of: Vec<Option<WireId>>,
    cost: Vec<f32>,
    ahead: Vec<(WireId, u32, u32)>,
    epoch: Vec<u32>,
    stamp: u32,
    tree_epoch: Vec<u32>,
    tree_delay: Vec<u32>,
    tree_stamp: u32,
    pub expanded: u64,
    saved: Option<Solution>,
    pub clocks: [f64; 4],
    pub floor: Vec<u32>,
    pub exponent: f32,
    pub memory: f32,
}

#[derive(Clone, Copy, PartialEq, PartialOrd)]
struct Key(f32);
impl Eq for Key {}
impl Ord for Key {
    fn cmp(&self, other: &Self) -> std::cmp::Ordering {
        self.0.total_cmp(&other.0)
    }
}

type Solution = (Vec<SiteId>, Vec<Route>, Vec<ConnDelay>, Vec<Option<WireId>>);

struct Saved {
    net: usize,
    route: Route,
    delay: Vec<ConnDelay>,
    pins: Vec<Option<WireId>>,
}

pub struct Outcome {
    pub overused: usize,
    pub report: Report,
}

const HOP_COST: f32 = 25.0;
const NONE: WireId = WireId::MAX;

impl<'a> Router<'a> {
    pub fn new(fabric: &'a Fabric, netlist: &'a Netlist, sites: &'a Sites, graph: &'a TimingGraph, site_of: &'a [SiteId]) -> Self {
        let wires = fabric.wires();
        Router {
            fabric,
            netlist,
            sites,
            graph,
            site_of: site_of.to_vec(),
            occupancy: vec![0; wires],
            history: vec![1.0; wires],
            routes: vec![Route::default(); netlist.nets.len()],
            delay: vec![ConnDelay::default(); graph.connections.len()],
            pin_of: vec![None; graph.connections.len()],
            cost: vec![0.0; wires],
            ahead: vec![(NONE, 0, 0); wires],
            epoch: vec![0; wires],
            stamp: 0,
            tree_epoch: vec![0; wires],
            tree_delay: vec![0; wires],
            tree_stamp: 0,
            expanded: 0,
            saved: None,
            clocks: [0.0; 4],
            floor: vec![],
            exponent: 1.0,
            memory: 0.0,
        }
    }

    pub fn reserve(&mut self, wire: WireId) {
        self.occupancy[wire as usize] += 1;
        self.history[wire as usize] = 1e9;
    }

    fn rip_up(&mut self, net: usize) {
        for hop in std::mem::take(&mut self.routes[net].hops) {
            self.occupancy[hop.wire as usize] -= 1;
        }
    }

    fn route_net(&mut self, net: usize, criticality: &[f32], pressure: f32) {
        let (driver, pin) = self.netlist.nets[net].driver.expect("driven net");
        let source = self.sites.source_wire(self.site_of[driver], pin);
        self.tree_stamp += 1;
        self.occupancy[source as usize] += 1;
        self.routes[net].hops.push(Hop { wire: source, from: NONE, pip: 0, delay: 0 });
        self.tree_epoch[source as usize] = self.tree_stamp;
        self.tree_delay[source as usize] = 0;
        let first = self.graph.first[net];
        let mut order: Vec<usize> = (first..self.graph.first[net + 1]).collect();
        order.sort_by(|a, b| criticality[*b].total_cmp(&criticality[*a]));
        for conn in order {
            self.route_connection(net, conn, criticality[conn].min(0.99), pressure);
        }
    }

    fn route_connection(&mut self, net: usize, conn: usize, criticality: f32, pressure: f32) {
        let sink = self.netlist.nets[net].sinks[self.graph.connections[conn].sink];
        let sites = self.sites;
        let target = sites.target(self.netlist, sink, self.site_of[sink.cell]);
        self.stamp += 1;
        let stamp = self.stamp;
        let mut heap: BinaryHeap<(Reverse<Key>, WireId)> = BinaryHeap::new();
        for hop in &self.routes[net].hops {
            let wire = hop.wire as usize;
            let remaining = target.delays[wire];
            if remaining == UNREACHED {
                continue;
            }
            let start = criticality * self.tree_delay[wire] as f32;
            self.cost[wire] = start;
            self.epoch[wire] = stamp;
            self.ahead[wire] = (NONE, 0, self.tree_delay[wire]);
            heap.push((Reverse(Key(start + remaining as f32)), hop.wire));
        }
        let mut best: Option<(f32, WireId, u16)> = None;
        while let Some((Reverse(Key(estimate)), wire)) = heap.pop() {
            if best.is_some_and(|b| b.0 <= estimate) {
                break;
            }
            let at = wire as usize;
            let here = self.cost[at];
            if estimate > here + target.delays[at] as f32 + 0.5 {
                continue;
            }
            self.expanded += 1;
            for &(pin, offset) in &target.pins {
                if pin == wire && self.tree_epoch[at] != self.tree_stamp {
                    let total = here + offset as f32;
                    if best.is_none_or(|b| total < b.0) {
                        best = Some((total, wire, offset));
                    }
                }
            }
            for edge in self.fabric.out(wire) {
                let to = edge.to as usize;
                let remaining = target.delays[to];
                if remaining == UNREACHED || self.tree_epoch[to] == self.tree_stamp {
                    continue;
                }
                let users = self.occupancy[to] as f32;
                let congestion = self.history[to] * (1.0 + users * pressure);
                let step = edge.delay as f32;
                let next = here + step * criticality + (1.0 - criticality) * (step + HOP_COST) * congestion;
                if self.epoch[to] != stamp || next < self.cost[to] - 1e-3 {
                    self.epoch[to] = stamp;
                    self.cost[to] = next;
                    self.ahead[to] = (wire, edge.pip, self.ahead[at].2 + edge.delay as u32);
                    heap.push((Reverse(Key(next + remaining as f32)), edge.to));
                }
            }
        }
        let (_, reached, offset) = best.unwrap_or_else(|| {
            panic!("no route on net {} to {}", self.netlist.nets[net].name, self.netlist.cells[sink.cell].name)
        });
        let mut branch = Vec::new();
        let mut wire = reached;
        while self.tree_epoch[wire as usize] != self.tree_stamp {
            let (from, pip, delay) = self.ahead[wire as usize];
            let step = delay - self.ahead_delay(from);
            branch.push((Hop { wire, from, pip, delay: step as u16 }, delay));
            wire = from;
        }
        for (hop, delay) in branch.into_iter().rev() {
            self.tree_epoch[hop.wire as usize] = self.tree_stamp;
            self.tree_delay[hop.wire as usize] = delay;
            self.occupancy[hop.wire as usize] += 1;
            self.routes[net].hops.push(hop);
        }
        let route = self.tree_delay[reached as usize];
        self.pin_of[conn] = Some(reached);
        let to_carry = match (sink.port, &self.netlist.cells[sink.cell].kind) {
            (Port::Lut(1 | 2), Kind::Logic(_)) => {
                let index = target.pins.iter().position(|(wire, _)| *wire == reached).expect("LUT pin");
                route + target.to_carry[index] as u32
            }
            _ => 0,
        };
        self.delay[conn] = ConnDelay { to_out: route + offset as u32, to_carry };
    }

    fn ahead_delay(&self, wire: WireId) -> u32 {
        if self.tree_epoch[wire as usize] == self.tree_stamp {
            self.tree_delay[wire as usize]
        } else {
            self.ahead[wire as usize].2
        }
    }

    fn path_wires(&self, net: usize) -> std::collections::HashMap<WireId, WireId> {
        self.routes[net].hops.iter().map(|hop| (hop.wire, hop.from)).collect()
    }

    fn crowded(&self, net: usize) -> Vec<usize> {
        let parents = self.path_wires(net);
        (self.graph.first[net]..self.graph.first[net + 1])
            .filter(|conn| {
                let mut wire = self.pin_of[*conn].expect("routed connection");
                loop {
                    if self.occupancy[wire as usize] > 1 {
                        return true;
                    }
                    match parents[&wire] {
                        NONE => return false,
                        from => wire = from,
                    }
                }
            })
            .collect()
    }

    fn reroute(&mut self, net: usize, dropped: &[usize], criticality: &[f32], pressure: f32) {
        let range = self.graph.first[net]..self.graph.first[net + 1];
        if dropped.len() == range.len() {
            self.rip_up(net);
            self.route_net(net, criticality, pressure);
            return;
        }
        let parents = self.path_wires(net);
        self.tree_stamp += 1;
        let keep = self.tree_stamp;
        for conn in range.filter(|c| !dropped.contains(c)) {
            let mut wire = self.pin_of[conn].expect("routed connection");
            while wire != NONE && self.tree_epoch[wire as usize] != keep {
                self.tree_epoch[wire as usize] = keep;
                wire = parents[&wire];
            }
        }
        let hops = std::mem::take(&mut self.routes[net].hops);
        for hop in hops {
            if self.tree_epoch[hop.wire as usize] == keep {
                self.tree_delay[hop.wire as usize] =
                    if hop.from == NONE { 0 } else { self.tree_delay[hop.from as usize] + hop.delay as u32 };
                self.routes[net].hops.push(hop);
            } else {
                self.occupancy[hop.wire as usize] -= 1;
            }
        }
        let mut order = dropped.to_vec();
        order.sort_by(|a, b| criticality[*b].total_cmp(&criticality[*a]));
        for conn in order {
            self.route_connection(net, conn, criticality[conn].min(0.99), pressure);
        }
    }

    pub fn attempt(&mut self, moves: &[(usize, SiteId)], straighten: &[usize], criticality: &[f32], target: i64, bound: f64) -> Option<f64> {
        let mut journal: Vec<Saved> = Vec::new();
        let old_sites: Vec<(usize, SiteId)> = moves.iter().map(|(cell, _)| (*cell, self.site_of[*cell])).collect();
        let mut dropped: std::collections::BTreeMap<usize, Vec<usize>> = std::collections::BTreeMap::new();
        for (cell, _) in moves {
            for (_, conn) in &self.graph.inputs[*cell] {
                let net = self.graph.connections[*conn].net;
                if self.netlist.nets[net].driver.is_some() {
                    dropped.entry(net).or_default().push(*conn);
                }
            }
        }
        for conn in straighten {
            dropped.entry(self.graph.connections[*conn].net).or_default().push(*conn);
        }
        for (cell, _) in moves {
            for net in self.netlist.driven(*cell) {
                dropped.insert(net, (self.graph.first[net]..self.graph.first[net + 1]).collect());
            }
        }
        for net in dropped.keys() {
            journal.push(self.save(*net));
        }
        for (net, conns) in &dropped {
            if conns.len() == self.graph.first[net + 1] - self.graph.first[*net] {
                self.rip_up(*net);
            }
        }
        for (cell, site) in moves {
            self.site_of[*cell] = *site;
        }
        let mut order: Vec<(usize, Vec<usize>)> = dropped.into_iter().filter(|(_, conns)| !conns.is_empty()).collect();
        let urgency = |conns: &[usize]| conns.iter().map(|c| criticality[*c]).fold(0.0f32, f32::max);
        order.sort_by(|a, b| urgency(&b.1).total_cmp(&urgency(&a.1)));
        let mut pressure = 4.0;
        let t0 = std::time::Instant::now();
        for (net, conns) in &order {
            self.reroute(*net, conns, criticality, pressure);
        }
        self.clocks[0] += t0.elapsed().as_secs_f64();
        let t1 = std::time::Instant::now();
        let mut raised: Vec<(usize, f32)> = Vec::new();
        let mut legal = false;
        let promising = self.excess(target) <= bound * 1.02;
        for _ in 0..if promising { 9 } else { 0 } {
            let crowded: Vec<(usize, Vec<usize>)> = (0..self.routes.len())
                .filter(|net| self.overused(*net))
                .map(|net| (net, self.crowded(net)))
                .filter(|(_, conns)| !conns.is_empty())
                .collect();
            if crowded.is_empty() {
                legal = true;
                break;
            }
            if crowded.len() > 12 {
                break;
            }
            for (net, _) in &crowded {
                for hop in &self.routes[*net].hops {
                    let wire = hop.wire as usize;
                    if self.occupancy[wire] > 1 {
                        raised.push((wire, self.history[wire]));
                        self.history[wire] += 0.7;
                    }
                }
            }
            for (net, conns) in crowded {
                if !journal.iter().any(|saved| saved.net == net) {
                    journal.push(self.save(net));
                }
                self.reroute(net, &conns, criticality, pressure);
            }
            pressure *= 2.0;
        }
        for (wire, value) in raised.into_iter().rev() {
            self.history[wire] = value;
        }
        self.clocks[1] += t1.elapsed().as_secs_f64();
        let t2 = std::time::Instant::now();
        let cost = legal.then(|| self.graph.excess(self.netlist, self.sites, &self.site_of, &self.delay, target)).filter(|c| *c <= bound);
        self.clocks[2] += t2.elapsed().as_secs_f64();
        if cost.is_none() {
            for saved in &journal {
                self.rip_up(saved.net);
            }
            for saved in journal {
                for hop in &saved.route.hops {
                    self.occupancy[hop.wire as usize] += 1;
                }
                let range = self.graph.first[saved.net]..self.graph.first[saved.net + 1];
                self.routes[saved.net] = saved.route;
                self.delay[range.clone()].copy_from_slice(&saved.delay);
                self.pin_of[range].copy_from_slice(&saved.pins);
            }
            for (cell, site) in old_sites {
                self.site_of[cell] = site;
            }
        }
        cost
    }

    pub fn excess(&self, target: i64) -> f64 {
        self.graph.excess(self.netlist, self.sites, &self.site_of, &self.delay, target)
    }

    pub fn input_criticality(&self, cell: usize, criticality: &[f32]) -> f32 {
        self.graph.inputs[cell].iter().map(|(_, conn)| criticality[*conn]).fold(0.0, f32::max)
    }

    pub fn output_criticality(&self, cell: usize, criticality: &[f32]) -> f32 {
        let nets = self.netlist.driven(cell);
        nets.iter().flat_map(|net| self.graph.first[*net]..self.graph.first[net + 1]).map(|conn| criticality[conn]).fold(0.0, f32::max)
    }

    pub fn checkpoint(&mut self) {
        self.saved = Some((self.site_of.clone(), self.routes.clone(), self.delay.clone(), self.pin_of.clone()));
    }

    pub fn restore(&mut self) {
        let Some((site_of, routes, delay, pin_of)) = self.saved.take() else { return };
        for net in 0..self.routes.len() {
            self.rip_up(net);
        }
        for hop in routes.iter().flat_map(|route| &route.hops) {
            self.occupancy[hop.wire as usize] += 1;
        }
        (self.site_of, self.routes, self.delay, self.pin_of) = (site_of, routes, delay, pin_of);
    }

    pub fn detours(&self, criticality: &[f32], threshold: f32) -> Vec<usize> {
        (0..self.graph.connections.len())
            .filter(|conn| criticality[*conn] > threshold && self.graph.timed[*conn])
            .filter(|conn| {
                let connection = self.graph.connections[*conn];
                let net = &self.netlist.nets[connection.net];
                let (driver, pin) = net.driver.expect("timed net");
                let sink = net.sinks[connection.sink];
                let target = self.sites.target(self.netlist, sink, self.site_of[sink.cell]);
                let floor = target.delays[self.sites.source_wire(self.site_of[driver], pin) as usize] as u32;
                self.delay[*conn].to_out > floor + 100
            })
            .collect()
    }

    fn save(&self, net: usize) -> Saved {
        let range = self.graph.first[net]..self.graph.first[net + 1];
        Saved { net, route: self.routes[net].clone(), delay: self.delay[range.clone()].to_vec(), pins: self.pin_of[range].to_vec() }
    }

    fn overused(&self, net: usize) -> bool {
        self.routes[net].hops.iter().any(|hop| self.occupancy[hop.wire as usize] > 1)
    }

    pub fn analyse(&self, traced: usize) -> Report {
        self.graph.analyse(self.netlist, self.sites, &self.site_of, &self.delay, Pins::Routed, traced)
    }

    pub fn run(&mut self, estimated: &Report, iterations: usize, verbose: bool) -> Outcome {
        let mut nets: Vec<usize> =
            (0..self.netlist.nets.len()).filter(|n| self.netlist.nets[*n].driver.is_some() && !self.netlist.nets[*n].sinks.is_empty()).collect();
        let exponent = self.exponent;
        let sharpen = |crit: &[f32]| -> Vec<f32> { crit.iter().map(|c| c.powf(exponent)).collect() };
        let mut criticality = sharpen(&estimated.criticality);
        nets.sort_by_key(|n| Reverse(self.netlist.nets[*n].sinks.len()));
        let mut pressure = 0.6;
        let mut best: Option<(u32, Vec<Route>, Vec<ConnDelay>, Vec<Option<WireId>>)> = None;
        let mut legal = 0;
        for iteration in 0..iterations {
            for net in &nets {
                let range = self.graph.first[*net]..self.graph.first[net + 1];
                let slow = iteration > 0 && range.clone().any(|c| criticality[c] > 0.8 && self.delay[c].to_out > self.floor[c] + 150);
                if iteration == 0 || slow || self.overused(*net) {
                    self.rip_up(*net);
                    self.route_net(*net, &criticality, pressure);
                }
            }
            let mut overused = 0;
            for wire in 0..self.occupancy.len() {
                if self.occupancy[wire] > 1 {
                    assert!(self.history[wire] < 1e9, "routing needs the reserved wire {}", self.fabric.wire_names[wire]);
                    overused += 1;
                    self.history[wire] += 0.5 * (self.occupancy[wire] - 1) as f32;
                }
            }
            let report = self.analyse(0);
            if verbose {
                eprintln!("  route {iteration}: {overused} overused, {:.3} ns, {} expanded", report.period as f64 / 1000.0, self.expanded);
            }
            let fresh = sharpen(&report.criticality);
            for (held, new) in criticality.iter_mut().zip(fresh) {
                *held = new.max(*held * self.memory);
            }
            pressure = (pressure * 1.35).min(1e4);
            if overused == 0 {
                if best.as_ref().is_none_or(|b| report.period < b.0) {
                    best = Some((report.period, self.routes.clone(), self.delay.clone(), self.pin_of.clone()));
                }
                legal += 1;
                pressure = 2.0;
                if legal == 12 {
                    break;
                }
            }
        }
        let Some((_, routes, delay, pin_of)) = best else {
            return Outcome { overused: 1, report: self.analyse(0) };
        };
        for net in &nets {
            self.rip_up(*net);
        }
        for hop in routes.iter().flat_map(|route| &route.hops) {
            self.occupancy[hop.wire as usize] += 1;
        }
        (self.routes, self.delay, self.pin_of) = (routes, delay, pin_of);
        Outcome { overused: 0, report: self.analyse(0) }
    }

    pub fn polish(&mut self, rounds: usize) -> Report {
        let mut best = self.analyse(0);
        for _ in 0..rounds {
            let mut critical: Vec<usize> = (0..self.graph.connections.len()).filter(|c| best.criticality[*c] > 0.97).collect();
            critical.sort_by(|a, b| best.criticality[*b].total_cmp(&best.criticality[*a]));
            let mut nets: Vec<usize> = critical.iter().map(|c| self.graph.connections[*c].net).collect();
            let mut seen = std::collections::HashSet::new();
            nets.retain(|n| seen.insert(*n));
            let mut improved = false;
            for net in nets {
                let range = self.graph.first[net]..self.graph.first[net + 1];
                let saved = (self.routes[net].clone(), self.delay[range.clone()].to_vec(), self.pin_of[range.clone()].to_vec());
                self.rip_up(net);
                let sharp: Vec<f32> = best.criticality.iter().map(|c| if *c > 0.97 { 0.99 } else { c.powi(8) }).collect();
                self.route_net(net, &sharp, 1e6);
                let report = self.analyse(0);
                let better = report.period < best.period || (report.period == best.period && total_negative(&report) < total_negative(&best));
                if better && !self.overused(net) {
                    improved = true;
                    best = report;
                } else {
                    self.rip_up(net);
                    for hop in &saved.0.hops {
                        self.occupancy[hop.wire as usize] += 1;
                    }
                    self.routes[net] = saved.0;
                    self.delay[range.clone()].copy_from_slice(&saved.1);
                    self.pin_of[range].copy_from_slice(&saved.2);
                }
            }
            if !improved {
                break;
            }
        }
        best
    }

    /// Take the delay of every connection from the pips of a finished FASM file.
    pub fn load(&mut self, fasm: &str) {
        let enabled: HashSet<&str> = fasm.lines().collect();
        let mut driver: HashMap<WireId, (WireId, u32)> = HashMap::new();
        for wire in 0..self.fabric.wires() as WireId {
            for edge in self.fabric.out(wire) {
                if enabled.contains(self.fabric.pip_names[edge.pip as usize].as_str()) {
                    assert!(driver.insert(edge.to, (wire, edge.delay as u32)).is_none(), "{} has two drivers", self.fabric.wire_names[edge.to as usize]);
                }
            }
        }
        let trace = |mut wire: WireId| {
            let mut total = 0;
            while let Some((from, delay)) = driver.get(&wire) {
                total += delay;
                wire = *from;
            }
            (wire, total)
        };
        for (conn, connection) in self.graph.connections.iter().enumerate() {
            let net = &self.netlist.nets[connection.net];
            let Some((cell, pin)) = net.driver else { continue };
            let source = self.sites.source_wire(self.site_of[cell], pin);
            let sink = net.sinks[connection.sink];
            let target = self.sites.target(self.netlist, sink, self.site_of[sink.cell]);
            let arrivals = target.pins.iter().enumerate().map(|(index, (wire, offset))| (trace(*wire), index, *offset));
            let ((_, route), index, offset) =
                arrivals.into_iter().find(|((root, _), _, _)| *root == source).unwrap_or_else(|| panic!("net {} does not reach a sink", net.name));
            let to_carry = target.to_carry.get(index).map_or(0, |step| route + *step as u32);
            self.delay[conn] = ConnDelay { to_out: route + offset as u32, to_carry };
        }
    }

    pub fn features(&self, net: usize) -> Vec<u32> {
        self.routes[net].hops.iter().filter(|hop| hop.from != NONE).map(|hop| hop.pip).collect()
    }
}

fn total_negative(report: &Report) -> i64 {
    let margin = report.period as i64 / 20;
    report.slack.iter().map(|s| (margin - s).max(0)).sum()
}

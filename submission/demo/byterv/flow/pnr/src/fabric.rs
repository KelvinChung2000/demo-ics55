use std::cmp::Reverse;
use std::collections::{BinaryHeap, HashMap};
use std::fs;
use std::path::Path;

pub type WireId = u32;
pub const UNREACHED: u16 = u16::MAX;

#[derive(Clone, Copy)]
pub struct Edge {
    pub to: WireId,
    pub delay: u16,
    pub pip: u32,
}

#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Tile {
    pub x: u8,
    pub y: u8,
}

#[derive(Default, Clone)]
pub struct BelTiming {
    pub delay: HashMap<(String, String), u32>,
    pub setup: HashMap<String, u32>,
    pub clock_to_out: HashMap<String, u32>,
}

impl BelTiming {
    pub fn arc(&self, from: &str, to: &str) -> u32 {
        self.delay[&(from.to_string(), to.to_string())]
    }
}

pub struct Fabric {
    pub wire_names: Vec<String>,
    wire_ids: HashMap<String, WireId>,
    first_out: Vec<u32>,
    edges_out: Vec<Edge>,
    first_in: Vec<u32>,
    edges_in: Vec<Edge>,
    pub pip_names: Vec<String>,
    pub logic: Vec<Tile>,
    pub macc: Vec<Tile>,
    pub pads: Vec<Tile>,
    pub timing: HashMap<(Tile, char), BelTiming>,
}

impl Tile {
    pub fn parse(text: &str) -> Tile {
        let (x, y) = text[1..].split_once('Y').expect("tile name XnYm");
        Tile { x: x.parse().expect("tile column"), y: y.parse().expect("tile row") }
    }
    pub fn wire(&self, name: &str) -> String {
        format!("X{}Y{}.{}", self.x, self.y, name)
    }
}

type PipKey = (String, String, String, String);

fn read_pips(path: &Path) -> Vec<(PipKey, u32, String)> {
    let text = fs::read_to_string(path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    text.lines()
        .filter(|line| !line.starts_with('#') && !line.is_empty())
        .map(|line| {
            let f: Vec<&str> = line.split(',').collect();
            let key = (f[0].into(), f[1].into(), f[2].into(), f[3].into());
            (key, f[4].parse().expect("pip delay"), f[5].to_string())
        })
        .collect()
}

fn picoseconds(text: &str) -> u32 {
    (text.parse::<f64>().expect("delay in ns") * 1000.0).round() as u32
}

fn read_timing(path: &Path) -> HashMap<(Tile, char), BelTiming> {
    let text = fs::read_to_string(path).unwrap_or_else(|e| panic!("{}: {e}", path.display()));
    let mut result: HashMap<(Tile, char), BelTiming> = HashMap::new();
    let mut current = None;
    for line in text.lines() {
        let f: Vec<&str> = line.split(',').collect();
        match f[0] {
            "BelBegin" => {
                let bel = (Tile::parse(f[1]), f[2].chars().next().expect("BEL letter"));
                assert!(result.insert(bel, BelTiming::default()).is_none(), "BEL {bel:?} is listed twice");
                current = Some(bel);
            }
            "BelEnd" => current = None,
            _ => {
                let Some(entry) = current.and_then(|bel| result.get_mut(&bel)) else { continue };
                match f[0] {
                    "Delay" => {
                        entry.delay.insert((f[1].into(), f[2].into()), picoseconds(f[3]));
                    }
                    "SetupHold" => {
                        entry.setup.insert(f[1].into(), picoseconds(f[3]));
                    }
                    "ClkToOut" => {
                        entry.clock_to_out.insert(f[1].into(), picoseconds(f[3]));
                    }
                    _ => {}
                }
            }
        }
    }
    result
}

impl Fabric {
    pub fn load(model: &Path) -> Fabric {
        let timed: HashMap<PipKey, u32> =
            read_pips(&model.join("t_pips.txt")).into_iter().map(|(key, delay, _)| (key, delay)).collect();
        let mut wire_names = Vec::new();
        let mut wire_ids = HashMap::new();
        let mut arcs = Vec::new();
        let mut pip_names = Vec::new();
        for (key, _, feature) in read_pips(&model.join("pips.txt")) {
            let delay = *timed.get(&key).unwrap_or_else(|| panic!("t_pips.txt has no delay for {key:?}. Unpack the timing model that matches pips.txt."));
            let mut wire = |tile: &str, name: &str| -> WireId {
                let full = format!("{tile}.{name}");
                *wire_ids.entry(full.clone()).or_insert_with(|| {
                    wire_names.push(full);
                    wire_names.len() as WireId - 1
                })
            };
            let (from, to) = (wire(&key.0, &key.1), wire(&key.2, &key.3));
            arcs.push((from, to, delay as u16));
            pip_names.push(format!("{}.{}", key.0, feature));
        }
        let count = wire_names.len();
        let index = |by_source: bool| {
            let mut first = vec![0u32; count + 1];
            for arc in &arcs {
                first[(if by_source { arc.0 } else { arc.1 }) as usize + 1] += 1;
            }
            for i in 0..count {
                first[i + 1] += first[i];
            }
            let mut fill = first.clone();
            let mut edges = vec![Edge { to: 0, delay: 0, pip: 0 }; arcs.len()];
            for (pip, arc) in arcs.iter().enumerate() {
                let (at, other) = if by_source { (arc.0, arc.1) } else { (arc.1, arc.0) };
                edges[fill[at as usize] as usize] = Edge { to: other, delay: arc.2, pip: pip as u32 };
                fill[at as usize] += 1;
            }
            (first, edges)
        };
        let (first_out, edges_out) = index(true);
        let (first_in, edges_in) = index(false);
        let mut sites: HashMap<String, Vec<Tile>> = HashMap::new();
        for line in fs::read_to_string(model.join("bel.txt")).expect("bel.txt").lines().filter(|l| !l.starts_with('#')) {
            let f: Vec<&str> = line.split(',').collect();
            if f.len() > 4 && f[3] == "A" {
                sites.entry(f[4].to_string()).or_default().push(Tile::parse(f[0]));
            }
        }
        let mut take = |kind: &str| sites.remove(kind).unwrap_or_else(|| panic!("no {kind} in bel.txt"));
        Fabric {
            wire_names,
            wire_ids,
            first_out,
            edges_out,
            first_in,
            edges_in,
            pip_names,
            logic: take("FABULOUS_LC"),
            macc: take("MACC_8x8_20"),
            pads: take("IOBUF"),
            timing: read_timing(&model.join("t_bel.v3.txt")),
        }
    }

    pub fn wire(&self, name: &str) -> WireId {
        *self.wire_ids.get(name).unwrap_or_else(|| panic!("no wire {name}"))
    }
    pub fn wires(&self) -> usize {
        self.wire_names.len()
    }
    pub fn out(&self, wire: WireId) -> &[Edge] {
        &self.edges_out[self.first_out[wire as usize] as usize..self.first_out[wire as usize + 1] as usize]
    }
    pub fn into(&self, wire: WireId) -> &[Edge] {
        &self.edges_in[self.first_in[wire as usize] as usize..self.first_in[wire as usize + 1] as usize]
    }

    pub fn delays_to(&self, targets: &[(WireId, u16)]) -> Vec<u16> {
        let mut best = vec![UNREACHED; self.wires()];
        let mut heap = BinaryHeap::new();
        for &(wire, offset) in targets {
            best[wire as usize] = best[wire as usize].min(offset);
            heap.push(Reverse((offset, wire)));
        }
        while let Some(Reverse((cost, wire))) = heap.pop() {
            if cost > best[wire as usize] {
                continue;
            }
            for edge in self.into(wire) {
                let next = cost.saturating_add(edge.delay);
                if next < best[edge.to as usize] {
                    best[edge.to as usize] = next;
                    heap.push(Reverse((next, edge.to)));
                }
            }
        }
        best
    }

    pub fn shortest_tree(&self, source: WireId) -> Vec<Option<(WireId, u32)>> {
        let mut parent = vec![None; self.wires()];
        let mut best = vec![u32::MAX; self.wires()];
        let mut heap = BinaryHeap::from([Reverse((0u32, source))]);
        best[source as usize] = 0;
        while let Some(Reverse((cost, wire))) = heap.pop() {
            if cost > best[wire as usize] {
                continue;
            }
            for edge in self.out(wire) {
                let next = cost + edge.delay as u32;
                if next < best[edge.to as usize] {
                    best[edge.to as usize] = next;
                    parent[edge.to as usize] = Some((wire, edge.pip));
                    heap.push(Reverse((next, edge.to)));
                }
            }
        }
        parent
    }

    pub fn tree_delay(&self, tree: &[Option<(WireId, u32)>], source: WireId, sink: WireId) -> u32 {
        let hops = self.branch(tree, source, sink);
        hops.iter()
            .map(|(wire, pip)| {
                let (from, _) = tree[*wire as usize].expect("tree wire");
                self.out(from).iter().find(|edge| edge.pip == *pip && edge.to == *wire).expect("tree edge").delay as u32
            })
            .sum()
    }

    pub fn branch(&self, tree: &[Option<(WireId, u32)>], source: WireId, sink: WireId) -> Vec<(WireId, u32)> {
        let mut hops = Vec::new();
        let mut wire = sink;
        while wire != source {
            let (from, pip) = tree[wire as usize]
                .unwrap_or_else(|| panic!("no path from {} to {}", self.wire_names[source as usize], self.wire_names[sink as usize]));
            hops.push((wire, pip));
            wire = from;
        }
        hops
    }
}

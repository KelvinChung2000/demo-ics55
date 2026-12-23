use crate::fabric::{Fabric, Tile, WireId, UNREACHED};
use crate::netlist::{Kind, Netlist, Port, Sink};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Mutex;

pub type SiteId = usize;
pub const SLOTS: usize = 8;
pub const LETTERS: [char; SLOTS] = ['A', 'B', 'C', 'D', 'E', 'F', 'G', 'H'];
pub const CAPTURE_EXTRA: u32 = 150;
pub const CLOCK_TO_OUT: u32 = 261;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum SiteKind {
    Logic,
    Macc,
    Pad,
    Buffer,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Class {
    AnyInput,
    Operand,
    Third,
    Enable,
    Reset,
}

const CLASSES: usize = 5;

pub struct Target {
    pub pins: Vec<(WireId, u16)>,
    pub to_carry: Vec<u16>,
    pub delays: Vec<u16>,
}

pub struct Sites {
    pub tiles: Vec<Tile>,
    pub logic_sites: usize,
    pub macc_sites: usize,
    pub columns: Vec<u8>,
    targets: Vec<Target>,
    source_wires: Vec<WireId>,
    estimates: Vec<u16>,
    pub macc_inputs: Vec<String>,
    pub carry_to_out: Vec<u32>,
    pub carry_to_carry: Vec<u32>,
    pub carry_gain: Vec<u32>,
    pub macc_clock_to_out: Vec<u32>,
    pub pad_clock_to_out: u32,
    pub pad_sites: usize,
    pub clock: Vec<i64>,
}

pub fn letter_wire(tile: Tile, slot: usize, pin: &str) -> String {
    tile.wire(&format!("L{}_{}", LETTERS[slot], pin))
}

pub const BUFFERS: [char; 2] = ['C', 'D'];

fn enable_delays(fabric: &Fabric, buffer: char) -> impl Iterator<Item = (Tile, u32)> + '_ {
    let source = fabric.wire(&format!("X0Y11.GBUF_{buffer}_OUT"));
    let tree = fabric.shortest_tree(source);
    fabric.logic.iter().map(move |tile| {
        let slowest = (0..SLOTS).map(|slot| fabric.tree_delay(&tree, source, fabric.wire(&letter_wire(*tile, slot, "EN"))));
        (*tile, slowest.max().expect("slots"))
    })
}

fn clock_arrivals(fabric: &Fabric, tiles: &[Tile], logic: usize, macc: usize, pads: usize, skew: bool) -> Vec<i64> {
    let source = fabric.wire("X0Y11.GBUF_A_OUT");
    let tree = fabric.shortest_tree(source);
    let clocked = logic + macc + pads;
    let mut arrivals: Vec<i64> = (0..clocked)
        .map(|site| {
            let pin = match site {
                s if s < logic => letter_wire(tiles[s], s % SLOTS, "CLK"),
                s if s < logic + macc => tiles[s].wire("CLK"),
                s => tiles[s].wire("A_CLK"),
            };
            fabric.tree_delay(&tree, source, fabric.wire(&pin)) as i64
        })
        .collect();
    let earliest = *arrivals.iter().min().expect("clock pins");
    arrivals.iter_mut().for_each(|at| *at = if skew { *at - earliest } else { 0 });
    arrivals.resize(tiles.len(), 0);
    arrivals
}

impl Sites {
    pub fn build(fabric: &Fabric, threads: usize, skew: bool) -> Sites {
        let mut tiles = Vec::new();
        for tile in &fabric.logic {
            tiles.extend([*tile; SLOTS]);
        }
        let logic_sites = tiles.len();
        tiles.extend(&fabric.macc);
        let macc_sites = fabric.macc.len();
        tiles.extend(&fabric.pads);
        let pad_sites = fabric.pads.len();
        tiles.extend([Tile { x: 0, y: 11 }; BUFFERS.len()]);
        let clock = clock_arrivals(fabric, &tiles, logic_sites, macc_sites, pad_sites, skew);
        let mut macc_inputs: Vec<String> = Vec::new();
        for (prefix, count) in [("A", 8), ("B", 8), ("C", 20)] {
            macc_inputs.extend((0..count).map(|k| format!("{prefix}{k}")));
        }
        macc_inputs.push("ACC_RST".into());
        macc_inputs.push("EN".into());
        let mut pins: Vec<Vec<(WireId, u16)>> = Vec::new();
        for site in 0..logic_sites {
            let (tile, slot) = (tiles[site], site % SLOTS);
            let timing = &fabric.timing[&(tile, LETTERS[slot])];
            let pin = |k: usize| (fabric.wire(&letter_wire(tile, slot, &format!("I{k}"))), timing.arc(&format!("I{k}"), "O") as u16);
            let setup = |name: &str| timing.setup[name] as u16;
            pins.push((0..4).map(pin).collect());
            pins.push(vec![pin(1), pin(2)]);
            pins.push(vec![pin(3)]);
            pins.push(vec![(fabric.wire(&letter_wire(tile, slot, "EN")), setup("EN"))]);
            pins.push(vec![(fabric.wire(&letter_wire(tile, slot, "SR")), setup("SR"))]);
        }
        for tile in &fabric.macc {
            for name in &macc_inputs {
                pins.push(vec![(fabric.wire(&tile.wire(name)), fabric.timing[&(*tile, 'A')].setup[name] as u16)]);
            }
        }
        for tile in &fabric.pads {
            for name in ["IN", "EN"] {
                pins.push(vec![(fabric.wire(&tile.wire(&format!("A_{name}"))), 60)]);
            }
        }
        for name in BUFFERS {
            let latest = enable_delays(fabric, name).map(|(tile, delay)| {
                let site = tiles.iter().position(|t| *t == tile).expect("logic tile");
                delay as i64 + fabric.timing[&(tile, 'A')].setup["EN"] as i64 - clock[site]
            });
            let through = fabric.timing[&(Tile { x: 0, y: 11 }, name)].arc("IN", "OUT") as i64;
            let offset = u16::try_from(through + latest.max().expect("enable pins")).expect("global enable delay");
            pins.push(vec![(fabric.wire(&format!("X0Y11.GBUF_{name}_IN")), offset)]);
        }
        let results: Vec<Mutex<Option<Target>>> = pins.iter().map(|_| Mutex::new(None)).collect();
        let next = AtomicUsize::new(0);
        std::thread::scope(|scope| {
            for _ in 0..threads {
                scope.spawn(|| loop {
                    let i = next.fetch_add(1, Ordering::Relaxed);
                    let Some(list) = pins.get(i) else { break };
                    let delays = fabric.delays_to(list);
                    *results[i].lock().expect("target lock") = Some(Target { pins: list.clone(), to_carry: vec![], delays });
                });
            }
        });
        let mut targets: Vec<Target> =
            results.into_iter().map(|slot| slot.into_inner().expect("target lock").expect("target computed")).collect();
        let mut gains = Vec::new();
        for site in 0..logic_sites {
            let timing = &fabric.timing[&(tiles[site], LETTERS[site % SLOTS])];
            let operand = |k: usize| timing.arc(&format!("I{k}"), "Co") as u16;
            targets[site * CLASSES + Class::AnyInput as usize].to_carry = vec![0, operand(1), operand(2), 0];
            targets[site * CLASSES + Class::Operand as usize].to_carry = vec![operand(1), operand(2)];
            gains.push(timing.arc("I2", "O") - timing.arc("I2", "Co"));
        }
        gains.resize(tiles.len(), 0);
        let mut source_wires = Vec::new();
        for site in 0..logic_sites {
            source_wires.push(fabric.wire(&letter_wire(tiles[site], site % SLOTS, "O")));
        }
        for tile in &fabric.macc {
            source_wires.extend((0..20).map(|k| fabric.wire(&tile.wire(&format!("Q{k}")))));
        }
        source_wires.extend(fabric.pads.iter().map(|tile| fabric.wire(&tile.wire("A_OUT"))));
        let mut estimates = Vec::with_capacity(targets.len() * source_wires.len());
        for target in &targets {
            estimates.extend(source_wires.iter().map(|wire| target.delays[*wire as usize]));
        }
        let mut columns: Vec<u8> = fabric.logic.iter().map(|tile| tile.x).collect();
        columns.sort_unstable();
        columns.dedup();
        let mut sites = Sites {
            tiles,
            logic_sites,
            macc_sites,
            columns,
            targets,
            source_wires,
            estimates,
            macc_inputs,
            carry_to_out: vec![0; logic_sites],
            carry_to_carry: vec![0; logic_sites],
            carry_gain: gains,
            macc_clock_to_out: (0..20).map(|k| fabric.timing[&(fabric.macc[0], 'A')].clock_to_out[&format!("Q{k}")]).collect(),
            pad_clock_to_out: 268,
            pad_sites,
            clock,
        };
        for site in 0..logic_sites {
            let Some(next) = sites.above(site) else { continue };
            let into = fabric.wire(&letter_wire(sites.tiles[next], next % SLOTS, "Ci"));
            let from = fabric.wire(&letter_wire(sites.tiles[site], site % SLOTS, "Co"));
            let hop = fabric.delays_to(&[(into, 0)])[from as usize];
            assert_ne!(hop, UNREACHED, "no carry path from site {site}");
            let timing = &fabric.timing[&(sites.tiles[next], LETTERS[next % SLOTS])];
            sites.carry_to_out[next] = hop as u32 + timing.arc("Ci", "O");
            sites.carry_to_carry[next] = hop as u32 + timing.arc("Ci", "Co");
        }
        sites
    }

    pub fn clocks(&self, site_of: &[SiteId]) -> Vec<i64> {
        site_of.iter().map(|site| self.clock[*site]).collect()
    }
    pub fn len(&self) -> usize {
        self.tiles.len()
    }
    pub fn kind(&self, site: SiteId) -> SiteKind {
        if site < self.logic_sites {
            SiteKind::Logic
        } else if site < self.logic_sites + self.macc_sites {
            SiteKind::Macc
        } else if site < self.logic_sites + self.macc_sites + self.pad_sites {
            SiteKind::Pad
        } else {
            SiteKind::Buffer
        }
    }
    pub fn letter(&self, site: SiteId) -> char {
        match self.kind(site) {
            SiteKind::Buffer => BUFFERS[site - self.logic_sites - self.macc_sites - self.pad_sites],
            _ => LETTERS[site % SLOTS],
        }
    }
    pub fn logic_site(&self, tile: Tile, slot: usize) -> Option<SiteId> {
        (0..self.logic_sites / SLOTS).find(|t| self.tiles[t * SLOTS] == tile).map(|t| t * SLOTS + slot)
    }
    pub fn above(&self, site: SiteId) -> Option<SiteId> {
        if site % SLOTS + 1 < SLOTS {
            return Some(site + 1);
        }
        let tile = self.tiles[site];
        (tile.y > 1).then(|| self.logic_site(Tile { x: tile.x, y: tile.y - 1 }, 0)).flatten()
    }

    fn target_index(&self, netlist: &Netlist, sink: Sink, site: SiteId) -> usize {
        match (&netlist.cells[sink.cell].kind, sink.port) {
            (Kind::Logic(logic), port) => {
                let class = match port {
                    Port::Lut(_) if logic.carry == crate::netlist::Carry::None => Class::AnyInput,
                    Port::Lut(3) => Class::Third,
                    Port::Lut(_) => Class::Operand,
                    Port::Enable => Class::Enable,
                    Port::Reset => Class::Reset,
                    Port::Block(_) => unreachable!("logic cells have no block pins"),
                };
                site * CLASSES + class as usize
            }
            (Kind::Macc(block), Port::Block(pin)) => {
                let name = &block.inputs[pin as usize].0;
                let index = self.macc_inputs.iter().position(|n| n == name).expect("MACC input pin");
                self.logic_sites * CLASSES + (site - self.logic_sites) * self.macc_inputs.len() + index
            }
            (Kind::Pad(block), Port::Block(pin)) => {
                let base = self.logic_sites * CLASSES + self.macc_sites * self.macc_inputs.len();
                let index = (block.inputs[pin as usize].0 == "EN") as usize;
                base + (site - self.logic_sites - self.macc_sites) * 2 + index
            }
            (Kind::Buffer(_), _) => {
                let pads = self.logic_sites + self.macc_sites;
                self.logic_sites * CLASSES + self.macc_sites * self.macc_inputs.len() + self.pad_sites * 2 + (site - pads - self.pad_sites)
            }
            _ => unreachable!("port does not match the cell kind"),
        }
    }
    pub fn target(&self, netlist: &Netlist, sink: Sink, site: SiteId) -> &Target {
        &self.targets[self.target_index(netlist, sink, site)]
    }
    pub fn target_base(&self, netlist: &Netlist, sink: Sink) -> (usize, usize) {
        let probe = match netlist.cells[sink.cell].kind {
            Kind::Logic(_) => 0,
            Kind::Macc(_) => self.logic_sites,
            Kind::Pad(_) => self.logic_sites + self.macc_sites,
            Kind::Buffer(_) => self.logic_sites + self.macc_sites + self.pad_sites,
        };
        let base = self.target_index(netlist, sink, probe);
        let stride = self.target_index(netlist, sink, probe + 1) - base;
        (base.wrapping_sub(stride.wrapping_mul(probe)), stride)
    }
    pub fn source_index(&self, site: SiteId, pin: u8) -> usize {
        match self.kind(site) {
            SiteKind::Logic => site,
            SiteKind::Macc => self.logic_sites + (site - self.logic_sites) * 20 + pin as usize,
            SiteKind::Pad => self.logic_sites + self.macc_sites * 20 + site - self.logic_sites - self.macc_sites,
            SiteKind::Buffer => unreachable!("a global buffer drives no routed net"),
        }
    }
    pub fn source_wire(&self, site: SiteId, pin: u8) -> WireId {
        self.source_wires[self.source_index(site, pin)]
    }
    #[inline]
    pub fn estimate(&self, target: usize, source: usize) -> u16 {
        self.estimates[target * self.source_wires.len() + source]
    }
}

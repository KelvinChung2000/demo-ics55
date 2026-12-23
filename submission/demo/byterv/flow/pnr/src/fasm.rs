use crate::fabric::{Fabric, WireId};
use crate::netlist::{Block, Carry, Control, Kind, Logic, Netlist, Port};
use crate::route::Router;
use crate::sites::*;
use crate::timing::TimingGraph;
use std::collections::BTreeSet;

pub struct Global {
    pub wires: BTreeSet<WireId>,
    pub pips: BTreeSet<u32>,
}

fn tree(fabric: &Fabric, source: &str, sinks: &[WireId]) -> Global {
    let source = fabric.wire(source);
    let parents = fabric.shortest_tree(source);
    let mut global = Global { wires: BTreeSet::new(), pips: BTreeSet::new() };
    for sink in sinks {
        for (wire, pip) in fabric.branch(&parents, source, *sink) {
            global.wires.insert(wire);
            global.pips.insert(pip);
        }
    }
    global
}

pub fn clock_tree(fabric: &Fabric, netlist: &Netlist, sites: &Sites, site_of: &[SiteId]) -> Global {
    let mut sinks = Vec::new();
    for (id, cell) in netlist.cells.iter().enumerate() {
        let site = site_of[id];
        let tile = sites.tiles[site];
        match &cell.kind {
            Kind::Logic(logic) if logic.ff => sinks.push(fabric.wire(&letter_wire(tile, site % SLOTS, "CLK"))),
            Kind::Logic(_) => {}
            Kind::Macc(_) => sinks.push(fabric.wire(&tile.wire("CLK"))),
            Kind::Pad(_) => sinks.push(fabric.wire(&tile.wire("A_CLK"))),
            Kind::Buffer(_) => {}
        }
    }
    tree(fabric, "X0Y11.GBUF_A_OUT", &sinks)
}

pub fn reset_tree(fabric: &Fabric, netlist: &Netlist, sites: &Sites, site_of: &[SiteId]) -> Global {
    let sinks: Vec<WireId> = netlist.nets[netlist.reset]
        .sinks
        .iter()
        .map(|sink| {
            assert_eq!(sink.port, Port::Reset, "reset reaches a LUT input of {}", netlist.cells[sink.cell].name);
            let site = site_of[sink.cell];
            fabric.wire(&letter_wire(sites.tiles[site], site % SLOTS, "SR"))
        })
        .collect();
    tree(fabric, "X0Y11.GBUF_B_OUT", &sinks)
}

pub fn enable_trees(fabric: &Fabric, netlist: &Netlist, sites: &Sites, site_of: &[SiteId]) -> Vec<Global> {
    let first = sites.logic_sites + sites.macc_sites + sites.pad_sites;
    let buffers = netlist.cells.iter().enumerate().filter_map(|(id, cell)| if let Kind::Buffer(net) = cell.kind { Some((id, net)) } else { None });
    buffers
        .map(|(id, net)| {
            let enabled = (0..netlist.cells.len()).filter(|cell| netlist.logic(*cell).is_some_and(|l| l.enable == Control::Net(net)));
            let sinks: Vec<WireId> = enabled
                .map(|cell| fabric.wire(&letter_wire(sites.tiles[site_of[cell]], site_of[cell] % SLOTS, "EN")))
                .collect();
            tree(fabric, &format!("X0Y11.GBUF_{}_OUT", BUFFERS[site_of[id] - first]), &sinks)
        })
        .collect()
}

fn permuted(logic: &Logic, pins: [Option<usize>; 4]) -> u16 {
    let mut init = 0;
    for address in 0..16 {
        let logical: usize = (0..4).filter(|k| pins[*k].is_some_and(|pin| address >> pin & 1 == 1)).map(|k| 1 << k).sum();
        init |= (logic.init >> logical & 1) << address;
    }
    init
}

fn ties(block: &Block, tile: &str, lines: &mut BTreeSet<String>) {
    for flag in &block.flags {
        lines.insert(format!("{tile}.A.{flag}"));
    }
}

fn ring(driver: &[Option<WireId>], start: WireId) -> Option<Vec<WireId>> {
    let mut path = vec![start];
    while let Some(from) = driver[path[path.len() - 1] as usize] {
        if let Some(entry) = path.iter().position(|wire| *wire == from) {
            return Some(path.split_off(entry));
        }
        path.push(from);
    }
    None
}

/// A multiplexer that no line programs passes its first input, so unused wires can drive each other in a ring.
fn open_rings(fabric: &Fabric, lines: &mut BTreeSet<String>) {
    let mut driver: Vec<Option<WireId>> = (0..fabric.wires() as WireId)
        .map(|wire| {
            let inputs = fabric.into(wire);
            inputs.iter().find(|edge| lines.contains(&fabric.pip_names[edge.pip as usize])).or(inputs.first()).map(|edge| edge.to)
        })
        .collect();
    for start in 0..fabric.wires() as WireId {
        while let Some(wires) = ring(&driver, start) {
            let (wire, edge) = wires
                .iter()
                .flat_map(|wire| fabric.into(*wire).iter().map(move |edge| (*wire, *edge)))
                .find(|(_, edge)| ring(&driver, edge.to).is_none())
                .unwrap_or_else(|| panic!("no input opens the ring at {}", fabric.wire_names[start as usize]));
            driver[wire as usize] = Some(edge.to);
            lines.insert(fabric.pip_names[edge.pip as usize].clone());
        }
    }
}

pub fn write(
    fabric: &Fabric,
    netlist: &Netlist,
    sites: &Sites,
    graph: &TimingGraph,
    site_of: &[SiteId],
    router: &Router,
    globals: &[Global],
) -> String {
    let mut lines = BTreeSet::new();
    let mut pips: BTreeSet<u32> = globals.iter().flat_map(|g| g.pips.iter().copied()).collect();
    for net in 0..netlist.nets.len() {
        for pip in router.features(net) {
            assert!(pips.insert(pip), "pip {} is used twice", fabric.pip_names[pip as usize]);
        }
    }
    lines.insert("X0Y11.USER_CLOCK.GBUF_A_IN".to_string());
    lines.insert("X0Y11.SYS_RESET_RESET.GBUF_B_IN".to_string());
    let mut free_pads: BTreeSet<SiteId> = (sites.logic_sites + sites.macc_sites..sites.logic_sites + sites.macc_sites + sites.pad_sites).collect();
    for (id, cell) in netlist.cells.iter().enumerate() {
        let site = site_of[id];
        let tile = format!("X{}Y{}", sites.tiles[site].x, sites.tiles[site].y);
        match &cell.kind {
            Kind::Logic(logic) => {
                let letter = LETTERS[site % SLOTS];
                let chained = logic.carry != Carry::None;
                let mut pins = [None; 4];
                for (port, conn) in &graph.inputs[id] {
                    if let Port::Lut(input) = port {
                        let wire = router.pin_of[*conn].expect("routed LUT input");
                        let pin = (0..4)
                            .find(|k| fabric.wire(&letter_wire(sites.tiles[site], site % SLOTS, &format!("I{k}"))) == wire)
                            .expect("LUT pin");
                        assert!(!pins.contains(&Some(pin)), "two inputs of {} share a pin", cell.name);
                        pins[*input as usize] = Some(pin);
                    }
                }
                if let Carry::From(previous) = logic.carry {
                    pins[0] = Some(0);
                    let below = site_of[previous];
                    assert_eq!(sites.above(below), Some(site), "broken carry chain at {}", cell.name);
                    let from = fabric.wire(&letter_wire(sites.tiles[below], below % SLOTS, "Co"));
                    let into = fabric.wire(&letter_wire(sites.tiles[site], site % SLOTS, "Ci"));
                    let parents = fabric.shortest_tree(from);
                    pips.extend(fabric.branch(&parents, from, into).iter().map(|hop| hop.1));
                }
                lines.insert(format!("{tile}.{letter}.INIT[15:0] = 16'b{:016b}", permuted(logic, pins)));
                if chained {
                    lines.insert(format!("{tile}.{letter}.I0mux"));
                }
                if logic.ff {
                    lines.insert(format!("{tile}.{letter}.FF"));
                    if logic.set {
                        lines.insert(format!("{tile}.{letter}.SET_NORESET"));
                    }
                    match logic.enable {
                        Control::Always => drop(lines.insert(format!("{tile}.VCC0.L{letter}_EN"))),
                        Control::Never => panic!("{} is never enabled", cell.name),
                        Control::Net(_) => {}
                    }
                    match logic.reset {
                        Control::Never => drop(lines.insert(format!("{tile}.GND0.L{letter}_SR"))),
                        Control::Always => panic!("{} is always reset", cell.name),
                        Control::Net(_) => {}
                    }
                }
            }
            Kind::Macc(block) => {
                ties(block, &tile, &mut lines);
                lines.insert(format!("{tile}.GND0.ACC_CI"));
                for (pin, value) in &block.ties {
                    lines.insert(format!("{tile}.{}0.{pin}", if *value { "VCC" } else { "GND" }));
                }
            }
            Kind::Buffer(_) => {}
            Kind::Pad(block) => {
                free_pads.remove(&site);
                ties(block, &tile, &mut lines);
                for (pin, value) in &block.ties {
                    lines.insert(format!("{tile}.{}0.A_{pin}", if *value { "VCC" } else { "GND" }));
                }
            }
        }
    }
    for site in free_pads {
        lines.insert(format!("X{}Y{}.GND0.A_EN", sites.tiles[site].x, sites.tiles[site].y));
    }
    lines.extend(pips.iter().map(|pip| fabric.pip_names[*pip as usize].clone()));
    open_rings(fabric, &mut lines);
    lines.into_iter().collect::<Vec<_>>().join("\n") + "\n"
}

use crate::netlist::{Carry, Kind, Netlist, Port};
use crate::phases::PHASES;
use crate::sites::*;
use crate::timing::{ConnId, TimingGraph};

type Lanes = [i32; PHASES];

const NONE: i32 = i32::MIN / 4;
const RANK: [i32; 4] = [0, 60, 200, 450];

#[derive(Clone, Copy)]
struct Arc {
    source: u32,
    conn: u32,
    mask: Lanes,
}

#[derive(Clone, Copy)]
struct CarryArc {
    source: u32,
    conn: u32,
    select: u32,
    mask: Lanes,
}

struct Link {
    source: u32,
    mask: Lanes,
}

struct Lut {
    node: u32,
    first: u32,
    count: u8,
    carry: Option<Link>,
}

struct Adder {
    node: u32,
    first: u32,
    count: u8,
    carry: Option<Link>,
}

enum Step {
    Lut(Lut),
    Adder(Adder),
}

struct End {
    source: u32,
    conn: u32,
    cell: u32,
}

pub struct FastTiming {
    steps: Vec<Step>,
    data: Vec<Lut>,
    ends: Vec<End>,
    arcs: Vec<Arc>,
    carry_arcs: Vec<CarryArc>,
    launch: Vec<(u32, i32, Lanes, u32)>,
    arrival: Vec<Lanes>,
    pub delay: Vec<i32>,
}

const DIRECT: u32 = u32::MAX;

fn mask(active: &[bool; PHASES]) -> Lanes {
    std::array::from_fn(|p| if active[p] { 0 } else { NONE })
}

#[inline(always)]
fn add(a: Lanes, b: i32, m: Lanes) -> Lanes {
    std::array::from_fn(|p| a[p] + b + m[p])
}

#[inline(always)]
fn high(a: Lanes, b: Lanes) -> Lanes {
    std::array::from_fn(|p| a[p].max(b[p]))
}

#[inline(always)]
fn low(a: Lanes, b: Lanes) -> Lanes {
    std::array::from_fn(|p| a[p].min(b[p]))
}

impl FastTiming {
    pub fn build(netlist: &Netlist, sites: &Sites, graph: &TimingGraph) -> FastTiming {
        let cells = netlist.cells.len() as u32;
        let table = &graph.phases;
        let mut fast = FastTiming {
            steps: vec![],
            data: vec![],
            ends: vec![],
            arcs: vec![],
            carry_arcs: vec![],
            launch: vec![],
            arrival: vec![[NONE; PHASES]; cells as usize * 2 + netlist.nets.len()],
            delay: vec![0; graph.connections.len()],
        };
        let block_node = |net: usize| cells * 2 + net as u32;
        let source_of = |conn: ConnId| -> Option<u32> {
            let net = graph.connections[conn].net;
            let (cell, _) = netlist.nets[net].driver.filter(|_| graph.timed[conn])?;
            Some(if netlist.logic(cell).is_some() { cell as u32 * 2 } else { block_node(net) })
        };
        for (id, cell) in netlist.cells.iter().enumerate() {
            match &cell.kind {
                Kind::Logic(logic) if logic.ff => {
                    fast.launch.push((id as u32 * 2, CLOCK_TO_OUT as i32, table.age[id].map(i32::from), id as u32));
                }
                Kind::Logic(_) => {}
                Kind::Macc(block) => {
                    for (pin, net) in &block.outputs {
                        let index: usize = pin[1..].parse().expect("Q index");
                        fast.launch.push((block_node(*net), sites.macc_clock_to_out[index] as i32, [0; PHASES], id as u32));
                    }
                }
                Kind::Buffer(_) => {}
                Kind::Pad(block) => {
                    for (_, net) in &block.outputs {
                        fast.launch.push((block_node(*net), sites.pad_clock_to_out as i32, [0; PHASES], id as u32));
                    }
                }
            }
        }
        let lut = |fast: &mut FastTiming, cell: usize, captured: Option<&[bool; PHASES]>| -> Lut {
            let first = fast.arcs.len() as u32;
            let gate = |active: &[bool; PHASES]| -> [bool; PHASES] {
                std::array::from_fn(|p| active[p] && captured.is_none_or(|c| c[p]))
            };
            for &(port, conn) in &graph.inputs[cell] {
                if let (Port::Lut(_), Some(source)) = (port, source_of(conn)) {
                    fast.arcs.push(Arc { source, conn: conn as u32, mask: mask(&gate(&table.to_out[conn])) });
                }
            }
            let carry = match netlist.logic(cell).map(|l| l.carry) {
                Some(Carry::From(below)) => Some(Link {
                    source: below as u32 * 2 + 1,
                    mask: mask(&gate(&table.carry_to_out[cell])),
                }),
                _ => None,
            };
            Lut { node: cell as u32 * 2, first, count: (fast.arcs.len() as u32 - first) as u8, carry }
        };
        for (cell, is_carry) in graph.topological() {
            let Some(logic) = netlist.logic(cell) else { continue };
            if !is_carry {
                if !logic.ff {
                    let step = lut(&mut fast, cell, None);
                    fast.steps.push(Step::Lut(step));
                }
                continue;
            }
            if logic.carry == Carry::None {
                continue;
            }
            let first = fast.carry_arcs.len() as u32;
            for &(port, conn) in &graph.inputs[cell] {
                if !matches!(port, Port::Lut(1) | Port::Lut(2)) {
                    continue;
                }
                let Some(source) = source_of(conn) else { continue };
                let mask = mask(&table.to_carry[conn]);
                match graph.selects(conn) {
                    None => fast.carry_arcs.push(CarryArc { source, conn: conn as u32, select: DIRECT, mask }),
                    Some(selects) => {
                        for select in selects {
                            let source = source_of(*select).expect("timed select");
                            fast.carry_arcs.push(CarryArc { source, conn: conn as u32, select: *select as u32, mask });
                        }
                    }
                }
            }
            let carry = match logic.carry {
                Carry::From(below) => Some(Link {
                    source: below as u32 * 2 + 1,
                    mask: mask(&table.carry_to_carry[cell]),
                }),
                _ => None,
            };
            let count = (fast.carry_arcs.len() as u32 - first) as u8;
            fast.steps.push(Step::Adder(Adder { node: cell as u32 * 2 + 1, first, count, carry }));
        }
        for cell in 0..netlist.cells.len() {
            if netlist.logic(cell).is_some_and(|l| l.ff) {
                let end = lut(&mut fast, cell, Some(&table.captures[cell]));
                fast.data.push(end);
            }
            for &(port, conn) in &graph.inputs[cell] {
                if let (false, Some(source)) = (matches!(port, Port::Lut(_)), source_of(conn)) {
                    fast.ends.push(End { source, conn: conn as u32, cell: cell as u32 });
                }
            }
        }
        fast
    }

    #[inline(always)]
    fn combine(&self, lut: &Lut, sites: &Sites, site_of: &[SiteId]) -> Lanes {
        let mut sorted = [[NONE; PHASES]; 4];
        for k in 0..lut.count as usize {
            let arc = &self.arcs[lut.first as usize + k];
            sorted[k] = add(self.arrival[arc.source as usize], self.delay[arc.conn as usize], arc.mask);
        }
        for (i, j) in [(0, 1), (2, 3), (0, 2), (1, 3), (1, 2)] {
            (sorted[i], sorted[j]) = (high(sorted[i], sorted[j]), low(sorted[i], sorted[j]));
        }
        let mut latest = sorted[0];
        for k in 1..4 {
            latest = high(latest, add(sorted[k], RANK[k], [0; PHASES]));
        }
        if let Some(link) = &lut.carry {
            let step = sites.carry_to_out[site_of[lut.node as usize / 2]];
            latest = high(latest, add(self.arrival[link.source as usize], step as i32, link.mask));
        }
        latest
    }

    pub fn excess(&mut self, sites: &Sites, site_of: &[SiteId], target: i32) -> (f64, i32) {
        for (node, base, ages, cell) in &self.launch {
            let base = base + sites.clock[site_of[*cell as usize]] as i32;
            self.arrival[*node as usize] = std::array::from_fn(|p| base - ages[p] * target);
        }
        for index in 0..self.steps.len() {
            match &self.steps[index] {
                Step::Lut(lut) => {
                    let latest = self.combine(lut, sites, site_of);
                    self.arrival[lut.node as usize] = latest;
                }
                Step::Adder(adder) => {
                    let site = site_of[adder.node as usize / 2];
                    let mut latest = [NONE; PHASES];
                    for arc in &self.carry_arcs[adder.first as usize..adder.first as usize + adder.count as usize] {
                        let mut step = self.delay[arc.conn as usize] - sites.carry_gain[site] as i32;
                        if arc.select != DIRECT {
                            step += self.delay[arc.select as usize];
                        }
                        latest = high(latest, add(self.arrival[arc.source as usize], step, arc.mask));
                    }
                    if let Some(link) = &adder.carry {
                        let step = sites.carry_to_carry[site];
                        latest = high(latest, add(self.arrival[link.source as usize], step as i32, link.mask));
                    }
                    self.arrival[adder.node as usize] = latest;
                }
            }
        }
        let mut total = 0.0f64;
        let mut worst = NONE;
        let mut score = |latest: Lanes, extra: i32| {
            for at in latest {
                let at = at + extra;
                worst = worst.max(at);
                if at > target {
                    let over = (at - target) as f64 / 100.0;
                    total += over * over * over;
                }
            }
        };
        for lut in &self.data {
            score(self.combine(lut, sites, site_of), CAPTURE_EXTRA as i32 - sites.clock[site_of[lut.node as usize / 2]] as i32);
        }
        for end in &self.ends {
            score(self.arrival[end.source as usize], self.delay[end.conn as usize] - sites.clock[site_of[end.cell as usize]] as i32);
        }
        (total, worst)
    }
}
